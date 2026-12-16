"""Monte Carlo combat simulator: predicts the win rate of the player vs a monster.

Pure logic, no I/O (the calibration CLI at the bottom is the only exception).

Model
-----
* Event-driven timeline. Items progress their cooldown at a rate of 1.0, 2.0 when
  Hasted, 0.5 when Slowed (Haste+Slow cancel), 0.0 when Frozen. Charge advances the
  cooldown immediately. Status durations stack additively.
* A global "pulse" every 0.5 s handles Burn (every pulse, decays by 1, half
  effect on Shield), Poison and Regen (every second pulse, ignore Shield) and
  Sandstorm (after ``SANDSTORM_START_S``, growing damage to both sides).
* Damage hits Shield first. Heal is capped at max HP and cleanses 5% of
  Burn/Poison. Crit (``CritChance``) doubles the item's numeric effects,
  ``Multicast`` repeats a use, ``AmmoMax`` limits uses, ``Lifesteal`` heals.
* Effects are built from the structured ``Abilities``/``Auras`` of ``GameData.db`` (see
  ``backend.sim_structured``: triggers, prerequisites, actions, targets, values and auras are
  handled generically). The tooltip text parser below is only the fallback for cards whose
  structure cannot be translated completely (``USE_STRUCTURED = False`` forces it).
  Effects that do not matter in combat (buy, sell, upgrade, XP, gold, ...) are skipped; the rest
  is reported in ``SimResult.unsupported_effects``.
* Tooltip fallback: effects derived from the resolved tooltips of ``gamedata.CardItem`` /
  ``SkillCard`` plus the tier attributes (``DamageAmount``, ``HasteTargets`` ...).
  Supported: on-use actions, "When you <event>, <action>" triggers,
  "When this is destroyed, <action>" + "Destroy this" (self-destroying items),
  "At the start of each fight, <action>", "Heated:/Chilled:" conditional lines (also when the item
  gets Heated/Chilled during the fight), Flying (start Flying, "When your items start Flying",
  "use a Flying item", per-Flying-item Rage) and Heat,
  "Shield X for each Chilled item you have", "Deal Damage equal to this item's
  Shield", "This has +X% Crit Chance for its first N use(s) each fight",
  self-scaling "this gains <N>" triggers (e.g. Refractor), Rage gain and the
  Enrage state (threshold/duration modifiers, "When you Enrage" / "When you stop
  being Enraged" triggers, "While you are Enraged" modifiers including the
  per-skill cooldown reduction from the card data).
  Everything else is reported in ``SimResult.unsupported_effects``.

Constants are deliberately module-level so the calibration against
``RunState.combat_history`` (``python -m backend.combat_sim calibrate``) can tune them.
"""

from __future__ import annotations

import json
import math
import random
import re
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Iterable

if TYPE_CHECKING:  # avoid a runtime import cycle once gamedata imports MonsterSpec
    from backend.gamedata import GameData

PULSE_S = 0.5
SANDSTORM_START_S = 30.0
SANDSTORM_GROWTH = 2.0  # sandstorm damage per pulse = GROWTH * n-th pulse
MAX_FIGHT_S = 120.0
HEAL_CLEANSE = 0.05
BURN_SHIELD_FACTOR = 0.5
DEFAULT_PLAYER_HP = 300
MAX_TRIGGER_DEPTH = 3
# GameData.db describes the base player state: the Rage keyword reaches Enraged at
# 100 Rage, and the monster player profiles carry EnragedDurationMax = 5000 ms.
RAGE_MAX = 100.0
ENRAGED_DURATION_S = 5.0

# Gestructureerde Abilities/Auras uit de speldata gebruiken; tooltip-tekst alleen als terugval.
USE_STRUCTURED = True

_TIER_ORDER = ("Bronze", "Silver", "Gold", "Diamond", "Legendary")

# ---------------------------------------------------------------------------
# Specs (the interface shared with the monster-data task and the optimizer)
# ---------------------------------------------------------------------------

KINDS_PLAYER = ("damage", "shield", "burn", "poison", "heal", "regen")
KINDS_CARD = ("haste", "slow", "freeze", "charge", "reload", "chill", "fly", "heat")


@dataclass
class Sel:
    """Generieke kaartselectie uit de gestructureerde speldata (``TTargetCard…``).

    ``rel``: section|self|adjacent|left|right|allleft|allright|leftmost|rightmost|source|target.
    ``side``: own|enemy|both. ``pred(fight, owner, item) -> bool`` filtert op voorwaarden.
    ``count`` > 0: kies zoveel willekeurige items (``random``); ``count_val`` bepaalt het aantal dynamisch.
    """

    rel: str = "section"
    side: str = "own"
    exclude_self: bool = False
    pred: Callable[..., bool] | None = field(default=None, repr=False)
    count: int = 0
    random: bool = False
    count_val: Callable[..., float] | None = field(default=None, repr=False)
    include_self: bool = False  # positioneel: de eigenaar zelf telt ook mee (IncludeOrigin)


@dataclass
class Effect:
    """One action. ``target`` for card actions: self|adjacent|all|random|left|right."""

    kind: str  # damage|shield|burn|poison|heal|regen|haste|slow|freeze|charge|reload|chill|fly|heat|destroy|rage|buff|cleanse
    amount: float  # HP-ish amount, or milliseconds for haste/slow/freeze/charge
    target: str = "self"
    count: int = 1
    exclude_self: bool = False
    tag: str = ""  # optional tag filter for card targets
    per_item_attr: str = ""  # "chilled": amount per own item carrying that combat attribute
    exclude_tag: str = ""  # card targets: skip items carrying this tag ("non-Weapons")
    attr: str = ""  # kind "buff": damage|shield|burn|poison|heal|regen|crit|multicast|...
    mode: str = "add"  # kind "buff": add|multiply
    per: str = ""  # dynamic scaling: self_damage|self_shield|max_hp_pct|rage_gained|enemy_burn|...
    condition: str = ""  # enraged|not_enraged|heated|chilled (conditional on-use line)
    state: str = ""  # card targets: only items that are "heated"|"flying" (dynamic combat state)
    nearest: bool = False  # card targets left/right: only the nearest `count` item(s) ("the item to the left")
    sel: Sel | None = None  # generieke doelselectie (gestructureerde data); heeft voorrang op target/tag/count
    val: Callable[..., float] | None = field(default=None, repr=False)  # dynamische waarde val(fight, side_idx, src, seen) (is al definitief)
    prereqs: tuple = field(default=(), repr=False)  # voorwaarden prereq(fight, side_idx, src) -> bool
    sign: float = 1.0  # buff: -1 voor Subtract
    on: str = ""  # speler-effecten: "self"|"foe"|"both" (standaard per soort: schade/burn/poison -> foe)
    cost: Callable[..., float] | float | None = field(default=None, repr=False)  # Tempo-kosten: alleen uitvoeren als er genoeg Tempo is


@dataclass
class Trigger:
    """``When you <event>, <effect>``. ``event``: use|fight_start|<kind>|crit|enrage|enrage_end|rage."""

    event: str
    effect: Effect
    scope: str = "any"  # use-events: any|adjacent|left|right|other|self
    tag: str = ""
    tags_any: tuple[str, ...] = ()
    exclude_tag: str = ""
    size: str = ""  # use-events: "Small"|"Medium"|"Large" (or "Small|Medium")
    sel: Sel | None = None  # gestructureerde data: filter op het item dat de gebeurtenis veroorzaakt
    tsel: Sel | None = None  # gestructureerde data: filter op de doelen van de actie (bv. "when you Haste this")
    once: bool = False  # fires at most once per fight
    extra_effects: list[Effect] = field(default_factory=list)


@dataclass
class Modifier:
    """Passive/conditional attribute modifier ("While you are Enraged, ...", auras)."""

    attr: str  # damage|shield|burn|poison|heal|regen|crit|multicast|cooldown_pct|cooldown_flat|...
    mode: str = "add"  # add|multiply
    amount: float = 0.0
    target: str = "self"  # self|all|weapons|friends|food|leftmost|rightmost|adjacent|player|...
    condition: str = ""  # enraged|not_enraged
    per: str = ""  # dynamic scaling (rage_gained|crit_chance|...)
    tags: tuple[str, ...] = ()  # attr "addtags": voegt deze types toe aan de geselecteerde items
    tags_from: Sel | None = None  # attr "addtags": neem de types van deze items over
    sel: Sel | None = None  # gestructureerde data: doelselectie (heeft voorrang op ``target``)
    val: Callable[..., float] | None = field(default=None, repr=False)  # dynamische waarde val(fight, side_idx, owner, item, seen)
    prereqs: tuple = field(default=(), repr=False)  # voorwaarden prereq(fight, side_idx, owner) -> bool


@dataclass
class ItemSpec:
    title: str
    cooldown_ms: int
    slots: int = 1
    position: int = 0  # left-most socket (0..9)
    tags: list[str] = field(default_factory=list)
    on_use: list[Effect] = field(default_factory=list)
    triggers: list[Trigger] = field(default_factory=list)
    crit_chance: float = 0.0  # 0..1
    multicast: int = 1
    ammo_max: int = 0  # 0 = unlimited
    lifesteal: bool = False
    template_id: str = ""
    tier: str = ""
    slot_effect: str = ""  # "Heated"/"Chilled" when the item sits in such a board slot
    first_uses_crit_chance: float = 0.0  # added crit chance (0..1) ...
    first_uses_crit_count: int = 0  # ... for this many uses each fight
    size: str = ""  # Small|Medium|Large (for "when you use a Small item")
    mods: list[Modifier] = field(default_factory=list)
    attrs: dict[str, Any] = field(default_factory=dict)  # tier-attributen (Custom_N, ...) voor dynamische waarden
    hidden_tags: list[str] = field(default_factory=list)
    enchantment: str = ""
    heroes: list[str] = field(default_factory=list)
    has_random: bool = False  # gestructureerde effecten met willekeurige doelen
    structured: bool = False  # effecten komen uit Abilities/Auras (niet uit tooltip-tekst)


@dataclass
class CombatantSpec:
    name: str
    max_hp: int
    shield: float = 0.0
    regen: float = 0.0
    items: list[ItemSpec] = field(default_factory=list)
    triggers: list[Trigger] = field(default_factory=list)  # from skills
    skills: list[str] = field(default_factory=list)  # titles, informational
    hero: str = ""  # held van de speler (voor "items van jouw held")
    mods: list[Modifier] = field(default_factory=list)  # passive/conditional skill modifiers
    unsupported: dict[str, int] = field(default_factory=dict)


@dataclass
class MonsterItemSpec:
    template_id: str
    tier: str = ""
    enchantment: str = ""
    socket: int | None = None


@dataclass
class MonsterSpec:
    """Monster data as exposed by ``GameData.monsters_by_encounter_id`` (HOME-165)."""

    encounter_id: str
    title: str
    health: int
    level: int = 0
    day: int = 0
    items: list[MonsterItemSpec] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)  # skill template ids
    slot_effects: dict[int, str] = field(default_factory=dict)


@dataclass
class SimResult:
    win_rate: float
    ci_low: float
    ci_high: float
    avg_duration: float
    avg_hp_left: float  # player HP at the end, averaged over all runs (0 on loss)
    runs: int
    wins: int = 0
    draws: int = 0
    deterministic: bool = False
    elapsed_ms: float = 0.0
    unsupported_effects: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "win_rate": round(self.win_rate, 4),
            "ci_low": round(self.ci_low, 4),
            "ci_high": round(self.ci_high, 4),
            "avg_duration": round(self.avg_duration, 2),
            "avg_hp_left": round(self.avg_hp_left, 1),
            "runs": self.runs,
            "wins": self.wins,
            "draws": self.draws,
            "deterministic": self.deterministic,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "unsupported_effects": dict(self.unsupported_effects),
        }


# ---------------------------------------------------------------------------
# Tooltip parsing
# ---------------------------------------------------------------------------

_ATTR_FOR_KIND = {
    "damage": "DamageAmount",
    "shield": "ShieldApplyAmount",
    "burn": "BurnApplyAmount",
    "poison": "PoisonApplyAmount",
    "heal": "HealAmount",
    "regen": "RegenApplyAmount",
    "haste": "HasteAmount",
    "slow": "SlowAmount",
    "freeze": "FreezeAmount",
    "charge": "ChargeAmount",
    "reload": "ReloadAmount",
}
_KIND_ATTR_NAME = {
    "damage": "DamageAmount",
    "shield": "ShieldApplyAmount",
    "burn": "BurnApplyAmount",
    "poison": "PoisonApplyAmount",
    "heal": "HealAmount",
    "regen": "RegenApplyAmount",
}
_TARGETS_ATTR = {
    "haste": "HasteTargets",
    "slow": "SlowTargets",
    "freeze": "FreezeTargets",
    "charge": "ChargeTargets",
    "reload": "ReloadTargets",
}
_ACTION_RE = re.compile(
    r"^(deal|shield|burn|poison|heal|regen|haste|slow|freeze|charge|reload|chill|heat|destroy|gain|cleanse)\b(.*)$",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_SECONDS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*s(?:econds?|econd\(s\))?\b", re.IGNORECASE)
_TRIGGER_RE = re.compile(r"^when (?:you|your items?) (.+),\s*(.+)$", re.IGNORECASE)
_TRIGGER_INSTEAD_RE = re.compile(  # the action itself contains commas: "..., if you are Enraged, ... instead"
    r"^when (?:you|your items?) ([^,]+),\s*(.+,\s*if you are enraged,\s*.+\s+instead)$", re.IGNORECASE
)
_DESTROY_TRIGGER_RE = re.compile(r"^when this is destroyed,\s*(.+)$", re.IGNORECASE)
_START_RE = re.compile(r"^at the start of (?:each|the|every) (?:fight|combat),?\s*(.+)$", re.IGNORECASE)
_SLOT_COND_RE = re.compile(r"^(heated|chilled):\s*(.+)$", re.IGNORECASE)
_FLY_RE = re.compile(r"^(.+?)\s+starts?\s+flying$", re.IGNORECASE)
_FLY_COUNT_RE = re.compile(r"^(?:(\d+)|an?|\{(?:ability|aura)\.[^}]*\})\s+(?:other\s+)?items?$", re.IGNORECASE)
_FLY_TRIGGER_RE = re.compile(r"^starts?\s+flying$", re.IGNORECASE)
_RAGE_PER_FLYING_RE = re.compile(r"^gain\s+(\d+(?:\.\d+)?)\s+rage\s+for each flying item you have$", re.IGNORECASE)
_ENRAGED_INSTEAD_RE = re.compile(r"^(.+?),\s*if you are enraged,\s*(.+?)\s+instead$", re.IGNORECASE)
_IF_ENRAGED_RE = re.compile(r"^if you are (enraged|not enraged),\s*(.+)$", re.IGNORECASE)
_WHILE_RE = re.compile(r"^while you are (enraged|not enraged),\s*(.+)$", re.IGNORECASE)
_FIRST_ANY_USE_RE = re.compile(r"^the first time any item is used(?: each fight)?,\s*(.+)$", re.IGNORECASE)
_ENRAGE_EVENTS = (
    (re.compile(r"^when you (?:enrage|become enraged),\s*(.+)$", re.IGNORECASE), "enrage"),
    (re.compile(r"^when you stop being enraged,\s*(.+)$", re.IGNORECASE), "enrage_end"),
    (re.compile(r"^when you gain rage,\s*(.+)$", re.IGNORECASE), "rage"),
    (re.compile(r"^when an enemy uses an item,\s*(.+)$", re.IGNORECASE), "enemy_use"),
)
_SHIELD_PER_CHILLED_RE = re.compile(
    r"^shield\s+(\d+(?:\.\d+)?)\s+for each chilled item you have$", re.IGNORECASE
)
_SHIELD_REF_RE = re.compile(r"^damage equal to this item's shield$", re.IGNORECASE)
_FIRST_USES_CRIT_RE = re.compile(
    r"^this has \+(\d+(?:\.\d+)?)% crit chance for its first (\d+) use(?:\(s\)|s)? each fight$",
    re.IGNORECASE,
)
_EVENT_WORDS = {
    "shield": "shield",
    "burn": "burn",
    "poison": "poison",
    "heal": "heal",
    "regen": "regen",
    "haste": "haste",
    "slow": "slow",
    "freeze": "freeze",
    "crit": "crit",
    "charge": "charge",
}
_REF_KIND = {
    "Damage": "damage",
    "Shield": "shield",
    "Burn": "burn",
    "Poison": "poison",
    "Heal": "heal",
    "Regen": "regen",
    "Crit": "crit",
    "Cooldown": "cooldown",
    "Charge": "charge",
    "Health": "max_hp",
    "Multicast": "multicast",
}
_ATTR_KINDS = {
    "DamageAmount": "damage",
    "ShieldApplyAmount": "shield",
    "BurnApplyAmount": "burn",
    "PoisonApplyAmount": "poison",
    "HealAmount": "heal",
    "RegenApplyAmount": "regen",
}
_DEFAULT_TAGS = (
    "Apparel", "Aquatic", "Core", "Dinosaur", "Dragon", "Drone", "Food", "Friend",
    "Instrument", "Loot", "Potion", "Property", "Ray", "Reagent", "Relic", "Tech",
    "Tool", "Toy", "Trap", "Vehicle", "Weapon",
)
_GAIN_KIND_WORDS = (
    ("crit chance", "crit"),
    ("crit", "crit"),
    ("damage", "damage"),
    ("burn", "burn"),
    ("poison", "poison"),
    ("shield", "shield"),
    ("heal", "heal"),
    ("regen", "regen"),
    ("multicast", "multicast"),
    ("charge", "charge"),
)
_WORD_NUMBERS = {
    "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0,
    "six": 6.0, "seven": 7.0, "eight": 8.0, "nine": 9.0, "ten": 10.0,
    "double": 2.0, "triple": 3.0, "half": 0.5,
}


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _hidden_refs(hidden_tags: Iterable[str] | None) -> list[str]:
    out: list[str] = []
    for ht in hidden_tags or ():
        if not isinstance(ht, str) or not ht.endswith("Reference"):
            continue
        kind = _REF_KIND.get(ht[: -len("Reference")])
        if kind and kind not in out:
            out.append(kind)
    return out


def _kinds_from_attrs(attrs: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key, kind in _ATTR_KINDS.items():
        if _num(attrs.get(key)) and kind not in out:
            out.append(kind)
    return out


def _attr_or_text(key: str, attrs: dict[str, Any], text: str | None) -> float | None:
    v = _num(attrs.get(key))
    if v is not None:
        return v
    if text and "{" not in text:
        m = _NUM_RE.search(text)
        if m:
            return float(m.group(1))
    return None


def _parse_factor(text: str) -> float | None:
    low = text.strip().lower()
    if low in _WORD_NUMBERS:
        return _WORD_NUMBERS[low]
    m = re.match(r"^(\d+(?:\.\d+)?)(?:\s*times?)?$", low)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*times?", low)
    if m:
        return float(m.group(1))
    for word, val in _WORD_NUMBERS.items():
        if re.search(rf"\b{word}\b", low):
            return val
    return None


def _cooldown_seconds(value: float) -> float:
    # A few tooltips render FlatCooldownReduction (milliseconds in the data) as
    # "reduced by 4000 seconds"; normal tooltips stay below 100 seconds.
    return value / 1000.0 if value >= 100 else value


def _custom_value(attrs: dict[str, Any], text: str | None, keys: tuple[str, ...] = ("Custom_0", "Custom_1")) -> float | None:
    for key in keys:
        v = _num(attrs.get(key))
        if v is not None:
            return v
    if text and "{" not in text:
        m = _NUM_RE.search(text)
        if m:
            return float(m.group(1))
    return None


def _parse_dynamic_action(verb: str, rest_l: str, attrs: dict[str, Any]) -> Effect | None:
    if verb == "deal":
        if not rest_l.startswith("damage"):
            return None
        kind = "damage"
        body = rest_l[len("damage"):].strip()
    elif verb in ("burn", "poison"):
        kind = verb
        body = rest_l.strip()
    elif verb in ("shield", "heal"):
        kind = verb
        body = rest_l.strip()
    else:
        return None
    m = re.match(r"^(?:equal to|for)\s+(.+)$", body)
    if not m:
        return None
    ref = m.group(1).strip().rstrip(".")
    if "{" in ref or "value" in ref:
        return None
    m = re.match(r"^(\d+(?:\.\d+)?)%\s+of your max health$", ref)
    if m:
        pct = _custom_value(attrs, None) or float(m.group(1))
        return Effect(kind=kind, amount=float(pct), per="max_hp_pct")
    m = re.match(r"^(\d+(?:\.\d+)?)%\s+of an enemy'?s max health$", ref)
    if m:
        pct = float(m.group(1))
        return Effect(kind=kind, amount=pct, per="enemy_max_hp_pct")
    if ref == "your shield":
        return Effect(kind=kind, amount=1.0, per="own_shield")
    m = re.match(r"^(.*?)\s*this item's\s+(damage|shield|burn|poison|heal|regen)$", ref)
    if m:
        prefix = m.group(1).strip()
        factor = _parse_factor(prefix) if prefix else 1.0
        if factor is None:
            return None
        if prefix and re.search(r"\d", prefix):
            cv = _num(attrs.get("Custom_0"))
            if cv is not None:
                factor = cv
        return Effect(kind=kind, amount=float(factor), per="self_" + m.group(2))
    if "the rage you" in ref and "gained this fight" in ref:
        prefix = ref.split("the rage you", 1)[0].strip()
        factor = _parse_factor(prefix) if prefix else 1.0
        if factor is None:
            return None
        if prefix and re.search(r"\d", prefix):
            cv = _num(attrs.get("Custom_0"))
            if cv is not None:
                factor = cv
        return Effect(kind=kind, amount=float(factor), per="rage_gained")
    m = re.match(r"^(.*?)\s*an enemy'?s burn$", ref)
    if m:
        factor = _parse_factor(m.group(1)) if m.group(1).strip() else 1.0
        if factor is None:
            return None
        return Effect(kind=kind, amount=float(factor), per="enemy_burn")
    return None


def _parse_gain_effects(
    body: str,
    attrs: dict[str, Any],
    refs: Iterable[str],
    self_kinds: Iterable[str],
    target: str = "self",
) -> list[Effect] | None:
    low = body.strip().rstrip(".").lower()
    if not low or "equal to" in low or "for each" in low:
        return None
    if any(w in low for w in ("value", "health", "types", "random", "gold", "ammo", "lifesteal", "reroll")):
        return None
    parts = [p.strip() for p in re.split(r"\s+and\s+|,\s*", low) if p.strip()]
    if not parts:
        return None
    refs_list = list(refs)
    kinds_list = list(self_kinds)
    out: list[Effect] = []
    for idx, part in enumerate(parts):
        explicit = None
        for word, kind in _GAIN_KIND_WORDS:
            if re.search(rf"\b{re.escape(word)}\b", part):
                explicit = kind
                break
        kind = explicit
        if kind is None:
            if kinds_list:
                kind = kinds_list[min(idx, len(kinds_list) - 1)]
            elif len(refs_list) == 1:
                kind = refs_list[0]
            elif refs_list:
                kind = refs_list[min(idx, len(refs_list) - 1)]
        if kind is None:
            return None
        pct = "%" in part
        clean = re.sub(r"\{[^}]*\}", "", part)
        text_num = _NUM_RE.search(clean)
        text_val = float(text_num.group(1)) if text_num else None
        cv_key = f"Custom_{idx}"
        value = _num(attrs.get(cv_key))
        if value is None:
            value = _num(attrs.get("Custom_0"))
        if value is None:
            value = text_val
        if kind == "multicast" and value is None:
            value = 1.0
        if value is None:
            return None
        if kind == "crit" or (kind in KINDS_PLAYER and pct and kind == "damage"):
            if pct and kind == "damage":
                # "+25% Damage": multiplicative scaling of this item's DamageAmount.
                out.append(Effect(kind="buff", amount=1.0 + value / 100.0, target=target, attr=kind, mode="multiply"))
            else:
                out.append(Effect(kind="buff", amount=float(value), target=target, attr=kind, mode="add"))
            continue
        out.append(Effect(kind="buff", amount=float(value), target=target, attr=kind, mode="add"))
    return out


def _buff_target_for_subject(subject: str) -> str:
    s = subject.lower()
    if "non-weapon" in s:
        return "nonweapons"
    if "adjacent" in s and "weapon" in s:
        return "adjacent_weapons"
    if "weapon" in s:
        return "weapons"
    if "friend" in s:
        return "friends"
    if "food" in s:
        return "food"
    if "burn" in s:
        return "burn_items"
    if "shield" in s:
        return "shield_items"
    if "heal" in s:
        return "heal_items"
    if "adjacent" in s:
        return "adjacent"
    if "leftmost" in s or "left-most" in s:
        return "leftmost"
    if "rightmost" in s or "right-most" in s:
        return "rightmost"
    return "all"


def _parse_self_or_board_gain(
    text: str,
    attrs: dict[str, Any],
    refs: Iterable[str],
    self_kinds: Iterable[str],
) -> list[Effect] | None:
    s = text.strip().rstrip(".")
    low = s.lower()
    # Eagle Sigil: your items gain Damage and Shield equal to their Crit Chance
    if re.match(r"^your items gain damage and shield equal to their crit chance$", low):
        return [
            Effect(kind="buff", amount=1.0, target="all", attr="damage", per="crit_chance"),
            Effect(kind="buff", amount=1.0, target="all", attr="shield", per="crit_chance"),
        ]
    # Boar Mask: deal damage and gain Shield equal to X% of your Max Health
    m = re.match(r"^deal damage and gain shield equal to (\d+(?:\.\d+)?)% of your max health$", low)
    if m:
        pct = _custom_value(attrs, m.group(1)) or float(m.group(1))
        return [
            Effect(kind="damage", amount=float(pct), per="max_hp_pct"),
            Effect(kind="shield", amount=float(pct), per="max_hp_pct"),
        ]
    # Flame/Toxic Sigil: your items gain Burn/Poison equal to X% of your Max Health
    m = re.match(
        r"^your items gain (damage|burn|poison|shield|heal|regen) equal to (\d+(?:\.\d+)?)% of your max health$",
        low,
    )
    if m:
        pct = _custom_value(attrs, m.group(2)) or float(m.group(2))
        return [
            Effect(kind="buff", amount=float(pct), target="all", attr=m.group(1), per="max_hp_pct")
        ]
    # Warding Glyphs: your Heal and Shield items gain N% Crit Chance
    m = re.match(r"^your heal and shield items gain (\d+(?:\.\d+)?)% crit chance$", low)
    if m:
        val = _custom_value(attrs, m.group(1)) or float(m.group(1))
        return [Effect(kind="buff", amount=float(val), target="heal_shield_items", attr="crit", mode="add")]
    # This gains ... / this gets ...
    m = re.match(r"^(?:this|it) (?:gains|gets)\s+(.+)$", low)
    if m:
        effs = _parse_gain_effects(m.group(1), attrs, refs, self_kinds, target="self")
        return effs
    # Double this item's X
    m = re.match(r"^double (?:this item's|its) (damage|burn|poison|shield|heal|regen|charge)$", low)
    if m:
        return [Effect(kind="buff", amount=2.0, target="self", attr=m.group(1), mode="multiply")]
    # Halve this item's cooldown
    if re.match(r"^(?:reduce this item's cooldown by half|this item's cooldown is halved)$", low):
        return [Effect(kind="buff", amount=50.0, target="self", attr="cooldown_pct", mode="add")]
    # Increase this item's Charge by N second(s)
    m = re.match(r"^increase this item's charge by (\d+(?:\.\d+)?) seconds?$", low)
    if m:
        val = _num(attrs.get("ChargeAmount")) or float(m.group(1)) * 1000.0
        return [Effect(kind="buff", amount=float(val), target="self", attr="charge", mode="add")]
    # Increase this item's Charge and Cooldown by N second(s) (Honey Badger)
    m = re.match(r"^increase this item's charge and cooldown by (\d+(?:\.\d+)?) seconds?$", low)
    if m:
        secs = float(m.group(1))
        return [
            Effect(kind="buff", amount=secs * 1000.0, target="self", attr="charge", mode="add"),
            Effect(kind="buff", amount=secs, target="self", attr="cooldown_add", mode="add"),
        ]
    # This freezes/slows an additional item
    m = re.match(r"^this (freezes|slows) an additional item$", low)
    if m:
        attr = "freeze_targets" if m.group(1) == "freezes" else "slow_targets"
        return [Effect(kind="buff", amount=1.0, target="self", attr=attr, mode="add")]
    # Double the Crit Chance of adjacent items (Wolf Mask)
    if low == "double the crit chance of adjacent items":
        return [Effect(kind="buff", amount=2.0, target="adjacent", attr="crit", mode="multiply")]
    # Your items gain ... / your Friends gain ... / adjacent Weapons gain ...
    m = re.match(r"^(your|adjacent)\s+(.+?)\s+gains?\s+(.+)$", low)
    if m:
        subject = (m.group(1) + " " + m.group(2)).strip()
        target = _buff_target_for_subject(subject)
        effs = _parse_gain_effects(m.group(3), attrs, refs, self_kinds, target=target)
        if effs:
            return effs
    return None


def _parse_fly(subject: str, attrs: dict[str, Any]) -> Effect | None:
    """"<subject> start(s) Flying" -> Effect(kind="fly"); the subject picks the target."""
    if subject in ("this", "it"):
        return Effect(kind="fly", amount=0.0, target="self")
    if subject in ("the item to the left", "the item to the right"):
        return Effect(kind="fly", amount=0.0, target=subject.rsplit(" ", 1)[1], count=1, nearest=True)
    if subject in ("adjacent items", "adjacent item"):
        return Effect(kind="fly", amount=0.0, target="adjacent", count=2)
    m = _FLY_COUNT_RE.match(subject)
    if m:
        n = int(_num(attrs.get("FlyingTargets")) or (m.group(1) or 1))
        return Effect(kind="fly", amount=0.0, target="random", count=max(1, n))
    return None


def parse_action(text: str, attrs: dict[str, Any] | None = None, tags: Iterable[str] = ()) -> Effect | None:
    """Parse one imperative tooltip sentence ("Deal 20 Damage", "Haste adjacent items 1s")."""
    attrs = attrs or {}
    s = text.strip().rstrip(".")
    m = _FLY_RE.match(s)
    if m:
        return _parse_fly(m.group(1).strip().lower(), attrs)
    m = _RAGE_PER_FLYING_RE.match(s)
    if m:
        return Effect(kind="rage", amount=float(m.group(1)), per="flying_items")
    m = _ACTION_RE.match(s)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    rest_l = rest.lower()
    if verb == "heat":
        if rest_l in ("an item", "another item"):
            return Effect(kind="heat", amount=0.0, target="random", exclude_self=rest_l.startswith("another"))
        if rest_l == "adjacent items":
            return Effect(kind="heat", amount=0.0, target="adjacent", count=2)
        return None
    if verb == "destroy":
        return Effect(kind="destroy", amount=0.0, target="self") if rest_l in ("this", "it") else None
    if verb == "chill":
        if rest_l != "another item":
            return None
        return Effect(kind="chill", amount=0.0, target="random", exclude_self=True)
    if verb == "cleanse":
        if rest_l == "half your burn and poison":
            return Effect(kind="cleanse", amount=0.5)
        return None
    if verb == "gain":
        if not rest_l.endswith("rage"):
            return None
        if "{" in rest:
            amount = _num(attrs.get("RageApplyAmount"))
        else:
            nm = _NUM_RE.search(rest)
            amount = float(nm.group(1)) if nm else _num(attrs.get("RageApplyAmount"))
        if amount:
            return Effect(kind="rage", amount=float(amount))
        return None
    if verb == "deal" and _SHIELD_REF_RE.match(rest_l):
        shield_v = _num(attrs.get("ShieldApplyAmount"))
        if not shield_v:
            return None
        return Effect(kind="damage", amount=float(shield_v))
    if verb == "shield":
        mp = _SHIELD_PER_CHILLED_RE.match(s)
        if mp:
            per = _num(attrs.get("Custom_0"))
            return Effect(
                kind="shield",
                amount=float(per) if per else float(mp.group(1)),
                per_item_attr="chilled",
            )
    dynamic = _parse_dynamic_action(verb, rest_l, attrs)
    if dynamic is not None:
        return dynamic
    if "equal to" in rest_l or "for each" in rest_l:
        return None
    if verb == "deal":
        if "damage" not in rest_l:
            return None
        kind = "damage"
    else:
        kind = verb
    attr_v = _num(attrs.get(_ATTR_FOR_KIND[kind]))
    if kind in KINDS_PLAYER:
        if rest_l and not re.match(r"^\d+(?:\.\d+)?(?:\s+damage)?$", rest_l):
            if not (attr_v and "{" in rest):
                return None  # "Shield equal to ...", "Burn the enemy ..." etc.
        nm = _NUM_RE.search(rest)
        amount = attr_v or (float(nm.group(1)) if nm and "{" not in rest else None)
        if not amount:
            return None
        return Effect(kind=kind, amount=float(amount))

    # card actions: amount in ms
    if attr_v:
        amount = attr_v
    else:
        secs = _SECONDS_RE.findall(rest)
        if not secs and kind != "reload":
            return None
        amount = float(secs[-1]) * 1000.0 if secs else 99.0
    count = int(_num(attrs.get(_TARGETS_ATTR[kind])) or 1)
    exclude_self = bool(re.search(r"\b(another|other)\b", rest_l))
    exclude_tag = ""
    if re.match(r"^(this|it)\b", rest_l):
        target = "self"
    elif "adjacent" in rest_l:
        target = "adjacent"
    elif "to the left" in rest_l or "on the left" in rest_l:
        target = "left"
    elif "to the right" in rest_l or "on the right" in rest_l:
        target = "right"
    elif re.search(r"\b(all|your)\b.*\bitems\b", rest_l) or rest_l.startswith("all ") or re.search(
        r"\byour\s+(?:non-)?(weapons?|friends?|foods?|tools?|potions?|relics?|properties?)\b", rest_l
    ):
        target = "all"
    else:
        target = "random"
    if re.search(r"\bnon-weapons?\b", rest_l):
        exclude_tag = "Weapon"
        target = "all"
    state = ""
    if re.search(r"\bheated\b", rest_l):
        state = "heated"
    elif re.search(r"\bflying\b", rest_l):
        state = "flying"
    nearest = target in ("left", "right") and bool(re.match(r"^the\b.*\bitem\b", rest_l))
    tag = ""
    for t in list(dict.fromkeys(list(tags) + list(_DEFAULT_TAGS))):
        if re.search(rf"\b{re.escape(t.lower())}s?\b", rest_l):
            tag = t
            break
    if exclude_tag and tag == exclude_tag:
        tag = ""
    return Effect(
        kind=kind,
        amount=float(amount),
        target=target,
        count=max(1, count),
        exclude_self=exclude_self,
        tag=tag,
        exclude_tag=exclude_tag,
        state=state,
        nearest=nearest,
    )


def _parse_trigger_actions(
    text: str,
    attrs: dict[str, Any],
    tags: Iterable[str],
    refs: Iterable[str],
    self_kinds: Iterable[str],
) -> list[Effect] | None:
    text = re.sub(r"\s*\[[^\]]*\]\s*$", "", text).strip()
    mi = _ENRAGED_INSTEAD_RE.match(text)
    if mi:
        base = parse_action(mi.group(1), attrs, tags)
        alt = parse_action(mi.group(2), attrs, tags)
        if base is None or alt is None:
            return None
        base.condition, alt.condition = "not_enraged", "enraged"
        return [base, alt]
    effs = _parse_self_or_board_gain(text, attrs, refs, self_kinds)
    if effs:
        return effs
    eff = parse_action(text, attrs, tags)
    if eff is not None:
        return [eff]
    low = text.strip().lower()
    if " and " in low and not low.startswith(("your ", "this ", "deal damage and")):
        parts = [p.strip() for p in low.split(" and ") if p.strip()]
        if len(parts) > 1:
            combined: list[Effect] = []
            for part in parts:
                sub = _parse_self_or_board_gain(part, attrs, refs, self_kinds)
                if sub:
                    combined.extend(sub)
                    continue
                one = parse_action(part, attrs, tags)
                if one is None:
                    return None
                combined.append(one)
            if combined:
                return combined
    return None


def _parse_use_condition(cond: str, tags: Iterable[str]) -> tuple[str, tuple[str, ...], str, str] | None:
    what = cond[3:].strip()
    low = what.lower()
    tag_list = list(dict.fromkeys(list(tags) + list(_DEFAULT_TAGS)))
    if "enemy" in low or "any player" in low:
        return None
    scope = "any"
    if "adjacent" in low:
        scope = "adjacent"
    elif "to the left" in low or "on the left" in low:
        scope = "left"
    elif "to the right" in low or "on the right" in low:
        scope = "right"
    elif re.search(r"\b(another|other)\b", low):
        scope = "other"
    elif low in ("this", "it"):
        scope = "self"
    exclude_tag = ""
    m = re.search(r"\bnon-([a-z]+)", low)
    if m:
        word = m.group(1).lower()
        for t in tag_list:
            if t.lower() == word or t.lower() + "s" == word:
                exclude_tag = t
                break
    sizes = []
    for sz in ("small", "medium", "large"):
        if re.search(rf"\b{sz}\b", low):
            sizes.append(sz.capitalize())
    tags_any: list[str] = []
    for state in ("flying", "heated"):
        if re.search(rf"\b{state}\b", low):
            tags_any.append("@" + state.capitalize())  # dynamic state, see _has_tag
    for t in tag_list:
        if t == exclude_tag:
            continue
        if re.search(rf"\b{re.escape(t.lower())}s?\b", low) and t not in tags_any:
            tags_any.append(t)
    if scope == "any" and not tags_any and not sizes and not exclude_tag and not re.match(r"^(an?|any) item$", low):
        return None
    return scope, tuple(tags_any), "|".join(sizes), exclude_tag


def parse_trigger(
    text: str,
    attrs: dict[str, Any] | None = None,
    tags: Iterable[str] = (),
    refs: Iterable[str] = (),
    self_kinds: Iterable[str] = (),
) -> Trigger | None:
    attrs = attrs or {}
    refs_list = list(refs)
    kinds_list = list(self_kinds) or _kinds_from_attrs(attrs)
    s = text.strip().rstrip(".")
    m = _START_RE.match(s)
    if m:
        effs = _parse_trigger_actions(m.group(1), attrs, tags, refs_list, kinds_list)
        return Trigger(event="fight_start", effect=effs[0], extra_effects=effs[1:]) if effs else None
    m = _DESTROY_TRIGGER_RE.match(s)
    if m:
        effs = _parse_trigger_actions(m.group(1), attrs, tags, refs_list, kinds_list)
        return Trigger(event="destroyed", effect=effs[0], extra_effects=effs[1:], scope="self") if effs else None
    m = _FIRST_ANY_USE_RE.match(s)
    if m:
        effs = _parse_trigger_actions(m.group(1), attrs, tags, refs_list, kinds_list)
        return Trigger(event="use", effect=effs[0], extra_effects=effs[1:], once=True) if effs else None
    for pat, ev in _ENRAGE_EVENTS:
        m = pat.match(s)
        if m:
            effs = _parse_trigger_actions(m.group(1), attrs, tags, refs_list, kinds_list)
            return Trigger(event=ev, effect=effs[0], extra_effects=effs[1:]) if effs else None
    m = _TRIGGER_INSTEAD_RE.match(s) or _TRIGGER_RE.match(s)
    if not m:
        return None
    cond = m.group(1).strip().lower()
    effs = _parse_trigger_actions(m.group(2), attrs, tags, refs_list, kinds_list)
    if not effs:
        return None
    if cond.startswith("use "):
        parsed = _parse_use_condition(cond, tags)
        if parsed is None:
            return None
        scope, tags_any, size, exclude_tag = parsed
        return Trigger(
            event="use",
            effect=effs[0],
            extra_effects=effs[1:],
            scope=scope,
            tag=tags_any[0] if len(tags_any) == 1 else "",
            tags_any=tags_any,
            size=size,
            exclude_tag=exclude_tag,
        )
    if _FLY_TRIGGER_RE.match(cond):
        return Trigger(event="fly_start", effect=effs[0], extra_effects=effs[1:])
    words = [w.strip() for w in re.split(r"\s+or\s+|,", cond) if w.strip()]
    events = [_EVENT_WORDS.get(w.split()[0]) for w in words]
    if not events or any(e is None for e in events) or any(len(w.split()) > 1 for w in words):
        return None
    if len(events) == 1:
        return Trigger(event=events[0], effect=effs[0], extra_effects=effs[1:])
    return Trigger(event="|".join(events), effect=effs[0], extra_effects=effs[1:])


def _inferred_attr(refs: Iterable[str], self_kinds: Iterable[str]) -> str | None:
    ref_list = [r for r in refs if r in ("damage", "shield", "burn", "poison", "heal", "regen", "crit")]
    kind_list = [k for k in self_kinds if k in ("damage", "shield", "burn", "poison", "heal", "regen", "crit")]
    if len(ref_list) == 1:
        return ref_list[0]
    if kind_list:
        return kind_list[0]
    if ref_list:
        return ref_list[0]
    return None


def _parse_aura_mods(
    cond: str,
    inner: str,
    attrs: dict[str, Any],
    refs: Iterable[str],
    self_kinds: Iterable[str],
) -> list[Modifier] | None:
    low = inner.strip().rstrip(".").lower()
    if not low:
        return None
    m = re.match(r"^your items' cooldowns are reduced by (\d+(?:\.\d+)?)%$", low)
    if m:
        val = _custom_value(attrs, None) or float(m.group(1))
        return [Modifier("cooldown_pct", "add", float(val), "all", cond)]
    m = re.match(r"^your items have \+(\d+(?:\.\d+)?)% crit chance$", low)
    if m:
        val = _custom_value(attrs, None) or float(m.group(1))
        return [Modifier("crit", "add", float(val), "all", cond)]
    m = re.match(r"^your items have \+(\d+(?:\.\d+)?) multicast$", low)
    if m:
        return [Modifier("multicast", "add", float(m.group(1)), "all", cond)]
    m = re.match(r"^your (burn|poison|shield|heal|regen) items have \+(\d+(?:\.\d+)?) (?:burn|poison|shield|heal|regen)$", low)
    if m:
        val = _custom_value(attrs, None) or float(m.group(2))
        return [Modifier(m.group(1), "add", float(val), "all", cond)]
    m = re.match(r"^your items have \+(\d+(?:\.\d+)?) (damage|burn|poison|shield|heal|regen)$", low)
    if m:
        val = _custom_value(attrs, None) or float(m.group(1))
        return [Modifier(m.group(2), "add", float(val), "all", cond)]
    m = re.match(r"^your items have \+(\d+(?:\.\d+)?)$", low)
    if m:
        attr = _inferred_attr(refs, self_kinds)
        if attr is None:
            return None
        val = _custom_value(attrs, None) or float(m.group(1))
        return [Modifier(attr, "add", float(val), "all", cond)]
    m = re.match(r"^your (.+?) items have double (damage|burn|poison|shield|heal|regen)$", low)
    if m:
        return [Modifier(m.group(2), "multiply", 2.0, _buff_target_for_subject(m.group(1) + " items"), cond)]
    m = re.match(r"^your items have double (damage|burn|poison|shield|heal|regen)$", low)
    if m:
        return [Modifier(m.group(1), "multiply", 2.0, "all", cond)]
    m = re.match(r"^this has (double|triple|.+?)\s*(damage|burn|poison|shield|heal|regen|charge)$", low)
    if m:
        factor = _parse_factor(m.group(1))
        if factor is None:
            return None
        return [Modifier(m.group(2), "multiply", factor, "self", cond)]
    if re.match(r"^this has double damage bonus$", low):
        return [Modifier("damage", "multiply", 2.0, "left", cond)]
    m = re.match(r"^this has \+(\d+(?:\.\d+)?)% crit chance$", low)
    if m:
        return [Modifier("crit", "add", float(m.group(1)), "self", cond)]
    m = re.match(r"^this has \+(\d+(?:\.\d+)?) multicast$", low)
    if m:
        return [Modifier("multicast", "add", float(m.group(1)), "self", cond)]
    m = re.match(
        r"^this has lifesteal and (?:its )?cooldown reduced by (\d+(?:\.\d+)?) second(?:\(s\)|s)?$", low
    )
    if m:
        secs = _cooldown_seconds(float(m.group(1)))
        return [
            Modifier("lifesteal", "add", 1.0, "self", cond),
            Modifier("cooldown_flat", "add", secs, "self", cond),
        ]
    m = re.match(r"^this has its cooldown reduced by (\d+(?:\.\d+)?) second(?:\(s\)|s)?$", low)
    if m:
        secs = _cooldown_seconds(float(m.group(1)))
        return [Modifier("cooldown_flat", "add", secs, "self", cond)]
    m = re.match(
        r"^your (leftmost|rightmost) item has its cooldown reduced by (\d+(?:\.\d+)?) second(?:\(s\)|s)?$",
        low,
    )
    if m:
        secs = _cooldown_seconds(float(m.group(2)))
        return [Modifier("cooldown_flat", "add", secs, m.group(1), cond)]
    if re.match(r"^your weapons? have lifesteal$", low):
        return [Modifier("lifesteal", "add", 1.0, "weapons", cond)]
    if re.match(r"^you take half damage$", low):
        return [Modifier("damage_taken_pct", "add", 50.0, "player", cond)]
    m = re.match(r"^this (freezes|slows) an additional item$", low)
    if m:
        attr = "freeze_targets" if m.group(1) == "freezes" else "slow_targets"
        return [Modifier(attr, "add", 1.0, "self", cond)]
    return None


def _parse_passive_line(s: str, attrs: dict[str, Any]) -> tuple[list[Modifier], list[Trigger]] | None:
    low = s.strip().rstrip(".").lower()
    if "rage to enrage" in low and "start of each fight" in low:
        val = _num(attrs.get("RageApplyAmount")) or _custom_value(attrs, None)
        if val is None:
            return None
        return (
            [Modifier("rage_max", "add", float(val), "player")],
            [Trigger("fight_start", Effect("rage", float(val)))],
        )
    m = re.match(r"^you require (\d+(?:\.\d+)?) less rage to enrage$", low)
    if m:
        return ([Modifier("rage_max", "add", -float(m.group(1)), "player")], [])
    if low == "your enrage lasts half as long":
        return ([Modifier("enraged_duration", "multiply", 0.5, "player")], [])
    m = re.match(
        r"^you are enraged for (\d+(?:\.\d+)?) second(?:\(s\)|s)? (longer|shorter)(?:\s*\[.*\])?$", low
    )
    if m:
        cv = _num(attrs.get("Custom_0"))
        secs = cv / 1000.0 if cv is not None else float(m.group(1))
        if m.group(2) == "shorter":
            secs = -secs
        return ([Modifier("enraged_duration", "add", float(secs), "player")], [])
    if low == "you have double rage gain":
        return ([Modifier("rage_mult", "multiply", 2.0, "player")], [])
    m = re.match(r"^you have \+(\d+(?:\.\d+)?)% max health$", low)
    if m:
        return ([Modifier("max_hp_pct", "add", float(m.group(1)), "player")], [])
    m = re.match(r"^you take (\d+(?:\.\d+)?)% less damage$", low)
    if m:
        return ([Modifier("damage_taken_pct", "add", float(m.group(1)), "player")], [])
    if re.match(r"^your items have \+crit chance equal to the rage you(?:'ve| have) gained this fight$", low):
        return ([Modifier("crit", "add", 1.0, "all", per="rage_gained")], [])
    m = re.match(r"^this has \+(\d+(?:\.\d+)?)% crit chance while you are (not )?enraged$", low)
    if m:
        cond = "not_enraged" if m.group(2) else "enraged"
        return ([Modifier("crit", "add", float(m.group(1)), "self", cond)], [])
    m = re.match(r"^adjacent items have \+(\d+(?:\.\d+)?)% crit chance$", low)
    if m:
        val = _custom_value(attrs, m.group(1)) or float(m.group(1))
        return ([Modifier("crit", "add", float(val), "adjacent")], [])
    m = re.match(r"^the item to the left has \+(\d+(?:\.\d+)?)$", low)
    if m:
        val = _custom_value(attrs, m.group(1)) or float(m.group(1))
        return ([Modifier("damage", "add", float(val), "left")], [])
    return None


def _classify_line(
    line: str,
    attrs: dict[str, Any],
    tags: Iterable[str],
    slot_effect: str,
    on_use: list[Effect] | None,
    triggers: list[Trigger],
    mods: list[Modifier] | None = None,
    refs: Iterable[str] = (),
    self_kinds: Iterable[str] = (),
) -> bool:
    """Parse one tooltip line into ``on_use``/``triggers``/``mods``; return False if unsupported."""
    if mods is None:
        mods = []
    s = line.strip()
    if not s:
        return True
    m = _SLOT_COND_RE.match(s)
    if m:
        if m.group(1).lower() != (slot_effect or "").lower():
            # not heated/chilled by its slot: the line can still switch on during the fight
            # (Microwave heats, Chill); other lines stay inactive, not "unsupported"
            if on_use is not None and not m.group(2).lower().startswith(("when ", "at the start")):
                dyn = parse_action(m.group(2), attrs, tags)
                if dyn is not None:
                    dyn.condition = m.group(1).lower()
                    on_use.append(dyn)
            return True
        s = m.group(2)
    m = _IF_ENRAGED_RE.match(s)
    if m:
        eff = parse_action(m.group(2), attrs, tags)
        if eff is None or on_use is None:
            return False
        eff.condition = m.group(1).lower().replace(" ", "_")
        on_use.append(eff)
        return True
    m = _WHILE_RE.match(s)
    if m:
        cond = m.group(1).lower().replace(" ", "_")
        mod_list = _parse_aura_mods(cond, m.group(2), attrs, refs, self_kinds)
        if mod_list is None:
            return False
        mods.extend(mod_list)
        return True
    passive = _parse_passive_line(s, attrs)
    if passive is not None:
        mod_list, extra_triggers = passive
        mods.extend(mod_list)
        triggers.extend(extra_triggers)
        return True
    if s.lower().startswith(("when ", "at the start", "the first time")):
        trg = parse_trigger(s, attrs, tags, refs, self_kinds)
        if trg is None:
            return False
        triggers.append(trg)
        return True
    if on_use is None:
        return False
    eff = parse_action(s, attrs, tags)
    if eff is None:
        return False
    on_use.append(eff)
    return True


def _attrs_for_tier(tier_attributes: dict[str, dict[str, Any]], tier: str, starting: str) -> dict[str, Any]:
    if tier in tier_attributes:
        return tier_attributes[tier]
    if tier in _TIER_ORDER:
        best: dict[str, Any] = {}
        for t in _TIER_ORDER[: _TIER_ORDER.index(tier) + 1]:
            if t in tier_attributes:
                best = tier_attributes[t]
        if best:
            return best
    return tier_attributes.get(starting) or next(iter(tier_attributes.values()), {})


def item_spec_from_card(
    card: Any,
    tier: str = "",
    position: int = 0,
    slot_effect: str = "",
    unsupported: dict[str, int] | None = None,
    known_tags: Iterable[str] = (),
) -> ItemSpec:
    """Build an ``ItemSpec`` from a ``gamedata.CardItem`` (already enchantment-applied)."""
    tier = tier or card.starting_tier
    attrs = _attrs_for_tier(card.tier_attributes or {}, tier, card.starting_tier)
    cooldown = int(_num(attrs.get("CooldownMax")) or card.cooldown_ms or 0)
    tags = list(dict.fromkeys(list(known_tags) + list(card.tags)))
    on_use: list[Effect] = []
    triggers: list[Trigger] = []
    mods: list[Modifier] = []
    refs = _hidden_refs(getattr(card, "hidden_tags", ()))
    self_kinds = _kinds_from_attrs(attrs)
    first_crit_chance = 0.0
    first_crit_uses = 0
    built = None
    if getattr(card, "structure", None) and USE_STRUCTURED:
        from backend import sim_structured

        built = sim_structured.build(card.structure, tier, attrs, title=card.title, cooldown_ms=cooldown)
        if built.ok:
            on_use.extend(built.on_use if cooldown > 0 else [])
            triggers.extend(built.triggers)
            mods.extend(built.mods)
        else:
            built = None
    for line in ([] if built is not None else card.tooltips):
        clean = re.sub(r"^\[[A-Za-z]+\]\s*", "", line)  # enchantment prefix from get_effective_item
        m_crit = _FIRST_USES_CRIT_RE.match(clean.strip().rstrip("."))
        if m_crit:
            # Data stores the per-tier use count in Custom_1 (the aura's tooltip source);
            # the resolved tooltip only carries the starting-tier number.
            uses_attr = _num(attrs.get("Custom_1"))
            uses = int(uses_attr) if uses_attr else int(m_crit.group(2))
            first_crit_chance = max(first_crit_chance, float(m_crit.group(1)) / 100.0)
            first_crit_uses = max(first_crit_uses, uses)
            continue
        if not _classify_line(
            clean, attrs, tags, slot_effect, on_use if cooldown > 0 else None, triggers, mods, refs, self_kinds
        ):
            if unsupported is not None:
                key = f"{card.title}: {clean}"
                unsupported[key] = unsupported.get(key, 0) + 1
    crit = float(_num(attrs.get("CritChance")) or 0.0)
    return ItemSpec(
        title=card.title,
        cooldown_ms=cooldown,
        slots=int(card.slots or 1),
        position=position,
        tags=list(card.tags),
        on_use=on_use,
        triggers=triggers,
        crit_chance=min(1.0, crit / 100.0 if crit > 1 else crit),
        multicast=max(1, int(_num(attrs.get("Multicast")) or 1)),
        ammo_max=int(_num(attrs.get("AmmoMax")) or 0),
        lifesteal=bool(_num(attrs.get("Lifesteal"))),
        template_id=card.id,
        tier=tier,
        slot_effect=slot_effect,
        first_uses_crit_chance=first_crit_chance,
        first_uses_crit_count=first_crit_uses,
        size=str(getattr(card, "size", "") or ""),
        mods=mods,
        attrs=dict(attrs),
        hidden_tags=list(getattr(card, "hidden_tags", []) or []),
        enchantment=str(getattr(card, "active_enchantment", "") or ""),
        heroes=list(getattr(card, "heroes", []) or []),
        has_random=bool(built is not None and built.has_random),
        structured=built is not None,
    )


def _skill_triggers(
    skill: Any,
    unsupported: dict[str, int],
    tags: Iterable[str],
    mods: list[Modifier] | None = None,
) -> list[Trigger]:
    out: list[Trigger] = []
    if mods is None:
        mods = []
    starting = str(getattr(skill, "starting_tier", "") or "")
    tier_attrs = getattr(skill, "tier_attributes", None) or {}
    attrs = _attrs_for_tier(tier_attrs, starting, starting) if tier_attrs else {}
    refs = _hidden_refs(getattr(skill, "hidden_tags", ()))
    self_kinds = _kinds_from_attrs(attrs)
    if getattr(skill, "structure", None) and USE_STRUCTURED:
        from backend import sim_structured

        built = sim_structured.build(skill.structure, starting, attrs, title=skill.title, is_skill=True)
        if built.ok:
            out.extend(built.triggers)
            mods.extend(built.mods)
            return out
    for line in skill.tooltips:
        if not _classify_line(line, attrs, tags, "", None, out, mods, refs, self_kinds):
            key = f"{skill.title}: {line}"
            unsupported[key] = unsupported.get(key, 0) + 1
    return out


def _all_tags(gamedata: Any) -> list[str]:
    cached = getattr(gamedata, "_combat_sim_tags", None)
    if cached is None:
        seen: dict[str, None] = {}
        for it in getattr(gamedata, "playable_items", []):
            for t in it.tags:
                seen.setdefault(t, None)
        cached = sorted(seen, key=len, reverse=True)
        try:
            gamedata._combat_sim_tags = cached
        except Exception:
            pass
    return cached


def _lookup_item(gamedata: Any, template_id: str, enchantment: str = "") -> Any:
    for tid in (template_id, template_id.lower()):
        card = gamedata.get_effective_item(tid, enchantment or None)
        if card is not None:
            return card
    return None


def _lookup_skill(gamedata: Any, template_id: str) -> Any:
    return gamedata.get_skill(template_id) or gamedata.get_skill(template_id.lower())


def _build_combatant(
    name: str,
    max_hp: int,
    gamedata: Any,
    items: Iterable[tuple[str, str, str, int | None]],
    skill_ids: Iterable[str],
    slot_effects: dict[int, str] | None = None,
) -> CombatantSpec:
    unsupported: dict[str, int] = {}
    tags = _all_tags(gamedata)
    specs: list[ItemSpec] = []
    next_pos = 0
    for template_id, tier, ench, socket in items:
        card = _lookup_item(gamedata, template_id, ench)
        if card is None:
            continue
        pos = int(socket) if socket is not None else next_pos
        next_pos = pos + int(card.slots or 1)
        effect = (slot_effects or {}).get(pos, "")
        specs.append(item_spec_from_card(card, tier, pos, effect, unsupported, tags))
    specs.sort(key=lambda s: s.position)
    triggers: list[Trigger] = []
    mods: list[Modifier] = []
    titles: list[str] = []
    for sid in skill_ids:
        sk = _lookup_skill(gamedata, sid) if sid else None
        if sk is None:
            continue
        titles.append(sk.title)
        triggers.extend(_skill_triggers(sk, unsupported, tags, mods))
    return CombatantSpec(
        name=name,
        max_hp=max(1, int(max_hp)),
        items=specs,
        triggers=triggers,
        skills=titles,
        mods=mods,
        unsupported=unsupported,
    )


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------


def from_run_state(run_state: Any, gamedata: "GameData") -> CombatantSpec:
    """Player combatant from the live ``RunState`` (board, tiers, enchantments, skills, HP)."""
    hp = run_state.health_max or run_state.health or DEFAULT_PLAYER_HP
    items = [(o.template_id, o.tier, o.enchantment, o.socket) for o in run_state.board]
    skills = [str(s.get("template_id") or "") for s in run_state.skills]
    spec = _build_combatant(
        run_state.hero or "Speler", hp, gamedata, items, skills, dict(run_state.slot_effects)
    )
    spec.hero = str(run_state.hero or "")
    return spec


def _field(obj: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(obj, dict) and obj.get(n) is not None:
            return obj[n]
        if not isinstance(obj, dict) and getattr(obj, n, None) is not None:
            return getattr(obj, n)
    return default


def from_monster(monster: Any, gamedata: "GameData") -> CombatantSpec:
    """Monster combatant from a ``MonsterSpec`` (or a dict / object with the same fields).

    Accepted fields: ``title|name``, ``health|hp|max_health``, ``items`` (each
    ``template_id``, ``tier``, ``enchantment``, ``socket``), ``skills`` (template ids or
    dicts with ``template_id``).
    """
    items = []
    for it in _field(monster, "items", default=[]) or []:
        if isinstance(it, str):
            items.append((it, "", "", None))
            continue
        items.append(
            (
                str(_field(it, "template_id", "id", default="")),
                str(_field(it, "tier", default="") or ""),
                str(_field(it, "enchantment", default="") or ""),
                _field(it, "socket", "position"),
            )
        )
    skills = []
    for s in _field(monster, "skills", default=[]) or []:
        skills.append(s if isinstance(s, str) else str(_field(s, "template_id", "id", default="")))
    hp = int(_field(monster, "health", "hp", "max_health", "health_max", default=0) or 0)
    slot_effects: dict[int, str] = {}
    raw_effects = _field(monster, "slot_effects", default={}) or {}
    if isinstance(raw_effects, dict):
        for k, v in raw_effects.items():
            try:
                slot_effects[int(k)] = str(v)
            except (TypeError, ValueError):
                continue
    return _build_combatant(
        str(_field(monster, "title", "name", default="Monster")),
        hp,
        gamedata,
        items,
        skills,
        slot_effects,
    )


def from_combat_record(fight: dict[str, Any], gamedata: "GameData", side: str) -> CombatantSpec:
    """Rebuild one side of a ``RunState.combat_history`` entry (positions unknown → list order)."""
    cards = fight.get("player_cards" if side == "player" else "opponent_cards") or []
    items = [
        (str(c.get("template_id") or ""), str(c.get("tier") or ""), str(c.get("enchantment") or ""), None)
        for c in cards
        if c.get("card_type", "Item") == "Item" and c.get("template_id")
    ]
    skills = [str(c.get("template_id") or "") for c in cards if c.get("card_type") == "Skill"]
    hp = fight.get("player_health_max" if side == "player" else "opponent_health_max") or DEFAULT_PLAYER_HP
    name = str(fight.get("player_hero") if side == "player" else fight.get("opponent_name") or "Tegenstander")
    return _build_combatant(name, int(hp), gamedata, items, skills)


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


class _Item:
    __slots__ = (
        "spec", "side", "idx", "remaining", "haste", "slow", "freeze", "ammo", "uses",
        "destroyed", "chilled", "heated", "flying", "add", "mult", "xtags",
    )

    def __init__(self, spec: ItemSpec, side: int, idx: int) -> None:
        self.spec = spec
        self.side = side
        self.idx = idx
        self.remaining = float(spec.cooldown_ms) / 1000.0
        self.haste = 0.0
        self.slow = 0.0
        self.freeze = 0.0
        self.ammo = spec.ammo_max
        self.uses = 0
        self.destroyed = False
        self.chilled = (spec.slot_effect or "").lower() == "chilled"
        self.heated = (spec.slot_effect or "").lower() == "heated"
        self.flying = False
        self.add: dict[str, float] = {}
        self.mult: dict[str, float] = {}
        self.xtags: set[str] = set()

    def base_rate(self) -> float:
        if self.freeze > 0:
            return 0.0
        h, s = self.haste > 0, self.slow > 0
        if h and not s:
            return 2.0
        if s and not h:
            return 0.5
        return 1.0

    def rate(self) -> float:
        return self.base_rate()

    def active(self) -> bool:
        return (
            not self.destroyed
            and self.spec.cooldown_ms > 0
            and (self.spec.ammo_max == 0 or self.ammo > 0)
        )


class _Side:
    __slots__ = (
        "spec", "hp", "max_hp", "shield", "burn", "poison", "regen", "items", "triggers",
        "rage", "rage_gained", "enraged_remaining", "fired_once", "padd", "tempo", "revived",
    )

    def __init__(self, spec: CombatantSpec, side: int) -> None:
        self.spec = spec
        self.hp = float(spec.max_hp)
        self.max_hp = float(spec.max_hp)
        self.shield = float(spec.shield)
        self.burn = 0.0
        self.poison = 0.0
        self.regen = float(spec.regen)
        self.items = [_Item(s, side, i) for i, s in enumerate(spec.items)]
        self.triggers: list[tuple[_Item | None, Trigger]] = [(None, t) for t in spec.triggers]
        for it in self.items:
            for t in it.spec.triggers:
                self.triggers.append((it, t))
        self.rage = 0.0
        self.rage_gained = 0.0
        self.enraged_remaining = 0.0
        self.fired_once: set[int] = set()
        self.padd: dict[str, float] = {}
        self.tempo = 0.0
        self.revived = False


def _call_val(v: Any, fight: Any, side_idx: int, src: Any) -> float:
    return float(v(fight, side_idx, src, set())) if callable(v) else float(v)


def _adjacent(a: ItemSpec, b: ItemSpec) -> bool:
    return a.position + a.slots == b.position or b.position + b.slots == a.position


class _Fight:
    def __init__(self, player: CombatantSpec, monster: CombatantSpec, rng: random.Random) -> None:
        self.rng = rng
        self.sides = (_Side(player, 0), _Side(monster, 1))
        self.t = 0.0
        self.storm_pulses = 0
        self.tsrc: _Item | None = None  # item dat de huidige trigger veroorzaakte (TriggerSource)
        self.ttgt: list[_Item] = []  # doelen van de actie die de trigger veroorzaakte (TriggerTarget)
        self._side_has_mods = [
            bool(s.spec.mods) or any(it.spec.mods for it in s.items) for s in self.sides
        ]
        # modifiers met een selectie op de tegenstander/beide kanten werken over de borden heen
        self._cross = any(
            m.sel is not None and m.sel.side != "own"
            for s in self.sides
            for m in list(s.spec.mods) + [m for it in s.items for m in it.spec.mods]
        )
        if self._cross:
            self._side_has_mods = [True, True]
        # index per kant: attribuut -> [(eigenaar, modifier)] (de mods zelf veranderen niet tijdens het gevecht)
        self._mod_index: list[dict[str, list]] = [{}, {}]
        for i, sd in enumerate(self.sides):
            for owner, mod in self._active_mods(sd):
                self._mod_index[i].setdefault(mod.attr, []).append((owner, mod))
        self._has_cd = [
            any(a in self._mod_index[i] for a in ("cooldown_pct", "cooldown_flat", "cooldown_add")) for i in (0, 1)
        ]
        self._init_tags()
        for side in self.sides:
            for it in side.items:
                if it.spec.structured and it.spec.ammo_max:
                    add_a, mult_a = self._item_attr_add_mult(side, it, "ammo_max")
                    it.ammo = max(1, int(round((it.spec.ammo_max + add_a) * mult_a)))
            add_pct = self._player_add(side, "max_hp_pct")
            add_abs = self._player_add(side, "max_hp")
            if add_pct or add_abs:
                side.max_hp = side.max_hp * (1.0 + add_pct / 100.0) + add_abs
                side.hp = side.max_hp
            side.regen += self._player_add(side, "regen_add")

    # -- modifier resolution -------------------------------------------------
    def _active_mods(self, side: _Side):
        for mod in side.spec.mods:
            yield None, mod
        for it in side.items:
            if it.destroyed:
                continue
            for mod in it.spec.mods:
                yield it, mod
        if self._cross:
            other = self.sides[1] if side is self.sides[0] else self.sides[0]
            for mod in other.spec.mods:
                if mod.sel is not None and mod.sel.side != "own":
                    yield None, mod
            for it in other.items:
                if it.destroyed:
                    continue
                for mod in it.spec.mods:
                    if mod.sel is not None and mod.sel.side != "own":
                        yield it, mod

    def _mod_cond(self, side: _Side, cond: str) -> bool:
        if not cond:
            return True
        if cond == "enraged":
            return side.enraged_remaining > 0
        if cond == "not_enraged":
            return side.enraged_remaining <= 0
        return False

    def _extreme_item(self, side: _Side, *, rightmost: bool) -> _Item | None:
        active = [it for it in side.items if not it.destroyed]
        if not active:
            return None
        return max(active, key=lambda it: it.spec.position) if rightmost else min(active, key=lambda it: it.spec.position)

    def _mod_target_item(self, side: _Side, mod: Modifier, owner: _Item | None, item: _Item) -> bool:
        if mod.sel is not None:
            return self._sel_match(mod.sel, owner, item, 0 if side is self.sides[0] else 1)
        t = mod.target
        if t == "player":
            return False
        if t == "self":
            return owner is not None and item is owner
        if t == "all":
            return True
        if t == "weapons":
            return "Weapon" in item.spec.tags
        if t == "friends":
            return "Friend" in item.spec.tags
        if t == "food":
            return "Food" in item.spec.tags
        if t == "nonweapons":
            return "Weapon" not in item.spec.tags
        if t == "shield_items":
            return any(e.kind == "shield" for e in item.spec.on_use)
        if t == "heal_items":
            return any(e.kind == "heal" for e in item.spec.on_use)
        if t == "heal_shield_items":
            return any(e.kind in ("heal", "shield") for e in item.spec.on_use)
        if t == "burn_items":
            return any(e.kind == "burn" for e in item.spec.on_use)
        if t == "leftmost":
            return item is self._extreme_item(side, rightmost=False)
        if t == "rightmost":
            return item is self._extreme_item(side, rightmost=True)
        if t == "adjacent":
            return owner is not None and _adjacent(owner.spec, item.spec)
        if t == "adjacent_weapons":
            return owner is not None and _adjacent(owner.spec, item.spec) and "Weapon" in item.spec.tags
        return False

    def _per_amount(
        self,
        per: str,
        amount: float,
        side: _Side,
        item: _Item | None,
        foe: _Side,
        seen: set[tuple[int, str]],
    ) -> float:
        if per == "max_hp_pct":
            return side.max_hp * amount / 100.0
        if per == "enemy_max_hp_pct":
            return foe.max_hp * amount / 100.0
        if per == "rage_gained":
            return side.rage_gained * amount
        if per == "flying_items":
            return sum(1 for i in side.items if i.flying and not i.destroyed) * amount
        if per == "enemy_burn":
            return foe.burn * amount
        if per == "own_shield":
            return side.shield * amount
        if item is not None:
            if per == "self_damage":
                return self._item_attr_value(side, item, "damage", seen) * amount
            if per == "self_shield":
                return self._item_attr_value(side, item, "shield", seen) * amount
            if per == "crit_chance":
                return self._item_crit_pct(side, item, seen) * amount
        return 0.0

    def _mod_value(self, side: _Side, item: _Item | None, mod: Modifier, seen: set[tuple[int, str]], owner: _Item | None = None) -> float:
        if mod.val is not None:
            return mod.val(self, owner.side if owner is not None else (0 if side is self.sides[0] else 1), owner, item, seen)
        if not mod.per:
            return mod.amount
        if mod.per == "rage_gained":
            return mod.amount * side.rage_gained
        if mod.per == "crit_chance" and item is not None:
            return mod.amount * self._item_crit_pct(side, item, seen)
        return mod.amount

    def _base_kind_amount(self, spec: ItemSpec, kind: str) -> float:
        for eff in spec.on_use:
            if eff.kind == kind and not eff.per and not eff.per_item_attr and eff.val is None:
                return eff.amount
        for trg in spec.triggers:
            if trg.effect.kind == kind and not trg.effect.per and trg.effect.val is None:
                return trg.effect.amount
        if spec.structured and kind in _KIND_ATTR_NAME:
            return float(_num(spec.attrs.get(_KIND_ATTR_NAME[kind])) or 0.0)
        return 0.0

    def _item_attr_add_mult(
        self,
        side: _Side,
        item: _Item,
        attr: str,
        seen: set[tuple[int, str]] | None = None,
    ) -> tuple[float, float]:
        if seen is None:
            seen = set()
        add = item.add.get(attr, 0.0)
        mult = item.mult.get(attr, 1.0)
        side_idx = 0 if side is self.sides[0] else 1
        if not self._side_has_mods[side_idx] and not add and mult == 1.0:
            return 0.0, 1.0
        key = (id(item), attr)
        if key in seen:
            return add, mult
        mods = self._mod_index[side_idx].get(attr)
        if not mods:
            return add, mult
        seen = seen | {key}
        for owner, mod in mods:
            if owner is not None and owner.destroyed:
                continue
            if not self._mod_cond(side, mod.condition):
                continue
            if not self._mod_target_item(side, mod, owner, item):
                continue
            if mod.prereqs and not self._prereqs_ok(mod.prereqs, owner.side if owner is not None else item.side, owner):
                continue
            val = self._mod_value(side, item, mod, seen, owner)
            if mod.mode == "multiply":
                mult *= val
            else:
                add += val
        return add, mult

    def _item_attr_value(
        self,
        side: _Side,
        item: _Item,
        kind: str,
        seen: set[tuple[int, str]] | None = None,
    ) -> float:
        base = self._base_kind_amount(item.spec, kind)
        add, mult = self._item_attr_add_mult(side, item, kind, seen)
        return (base + add) * mult

    def _item_crit_pct(
        self,
        side: _Side,
        item: _Item,
        seen: set[tuple[int, str]] | None = None,
    ) -> float:
        base = item.spec.crit_chance * 100.0
        add, mult = self._item_attr_add_mult(side, item, "crit", seen)
        return max(0.0, (base + add) * mult)

    def _player_add(self, side: _Side, attr: str) -> float:
        total = side.padd.get(attr, 0.0)
        for owner, mod in self._active_mods(side):
            if mod.target != "player" or mod.attr != attr or not self._mod_cond(side, mod.condition):
                continue
            if mod.prereqs and not self._prereqs_ok(mod.prereqs, 0 if side is self.sides[0] else 1, owner):
                continue
            val = self._mod_value(side, None, mod, set(), owner)
            if mod.mode == "add":
                total += val
        return total

    def _player_mult(self, side: _Side, attr: str) -> float:
        total = 1.0
        for owner, mod in self._active_mods(side):
            if mod.target != "player" or mod.attr != attr or not self._mod_cond(side, mod.condition):
                continue
            if mod.prereqs and not self._prereqs_ok(mod.prereqs, 0 if side is self.sides[0] else 1, owner):
                continue
            if mod.mode == "multiply":
                total *= self._mod_value(side, None, mod, set(), owner)
        return total

    def _rage_max(self, side: _Side) -> float:
        return max(1.0, RAGE_MAX + self._player_add(side, "rage_max"))

    def _enraged_duration(self, side: _Side) -> float:
        base = max(0.1, ENRAGED_DURATION_S + self._player_add(side, "enraged_duration"))
        return max(0.1, base * self._player_mult(side, "enraged_duration"))

    def _item_rate(self, side: _Side, it: _Item) -> float:
        rate = it.base_rate()
        side_idx = 0 if side is self.sides[0] else 1
        if not self._has_cd[side_idx] and not it.add and not it.mult:
            return rate
        add_cdr, mult_cdr = self._item_attr_add_mult(side, it, "cooldown_pct")
        pct = add_cdr * mult_cdr
        if pct:
            pct = max(0.0, min(95.0, pct))
            rate *= 1.0 / (1.0 - pct / 100.0)
        add_flat, mult_flat = self._item_attr_add_mult(side, it, "cooldown_flat")
        flat = add_flat * mult_flat
        if flat:
            base = max(0.1, it.spec.cooldown_ms / 1000.0)
            if flat >= base:
                flat = base - 0.1
            rate *= base / (base - flat)
        add_more, mult_more = self._item_attr_add_mult(side, it, "cooldown_add")
        more = add_more * mult_more
        if more:
            base = max(0.1, it.spec.cooldown_ms / 1000.0)
            rate *= base / (base + more)
        return rate

    def _item_has_lifesteal(self, side: _Side, item: _Item) -> bool:
        if item.spec.lifesteal:
            return True
        add, mult = self._item_attr_add_mult(side, item, "lifesteal")
        return add * mult > 0

    # -- player-level effects ------------------------------------------------
    def _damage(self, target: _Side, amount: float) -> float:
        reduction = max(0.0, min(100.0, self._player_add(target, "damage_taken_pct")))
        if reduction:
            amount *= 1.0 - reduction / 100.0
        absorbed = min(target.shield, amount)
        target.shield -= absorbed
        rest = amount - absorbed
        target.hp -= rest
        return rest

    def _heal(self, side: _Side, amount: float) -> None:
        side.hp = min(side.max_hp, side.hp + amount)
        side.burn = max(0.0, side.burn - side.burn * HEAL_CLEANSE)
        side.poison = max(0.0, side.poison - side.poison * HEAL_CLEANSE)

    # -- dynamische types (aura's die types toevoegen) ---------------------------
    def _tags(self, item: _Item) -> set[str]:
        return set(item.spec.tags) | item.xtags

    def _init_tags(self) -> None:
        mods = [
            (own, it, m)
            for own, side in enumerate(self.sides)
            for it, m in ([(None, m) for m in side.spec.mods] + [(i, m) for i in side.items for m in i.spec.mods])
            if m.attr == "addtags"
        ]
        if not mods:
            return
        for _ in range(2):  # twee rondes: voorwaarden kunnen op eerder toegevoegde types leunen
            for own, owner, m in mods:
                for side_i, side in enumerate(self.sides):
                    for it in side.items:
                        if m.sel is None or not self._sel_match(m.sel, owner, it, own):
                            continue
                        if m.prereqs and not self._prereqs_ok(m.prereqs, own, owner):
                            continue
                        add = set(m.tags)
                        if m.tags_from is not None:
                            for src in self._sel_items(m.tags_from, own, owner, pick=False):
                                add |= self._tags(src)
                        it.xtags |= add

    # -- gestructureerde selecties, voorwaarden en waarden ----------------------
    def _pool(self, sel: Sel, own_idx: int) -> list[_Item]:
        out: list[_Item] = []
        if sel.side in ("own", "both"):
            out.extend(i for i in self.sides[own_idx].items if not i.destroyed)
        if sel.side in ("enemy", "both"):
            out.extend(i for i in self.sides[1 - own_idx].items if not i.destroyed)
        return out

    def _sel_match(self, sel: Sel, owner: _Item | None, item: _Item, own_idx: int) -> bool:
        """Valt ``item`` onder de selectie ``sel`` van ``owner`` (None = speler/skill)?"""
        if item.destroyed:
            return False
        if sel.side == "own" and item.side != own_idx:
            return False
        if sel.side == "enemy" and item.side == own_idx:
            return False
        rel = sel.rel
        if rel == "self":
            if owner is None or item is not owner:
                return False
        elif rel == "source":
            if self.tsrc is None or item is not self.tsrc:
                return False
        elif rel == "target":
            if item not in self.ttgt:
                return False
        elif rel in ("adjacent", "left", "right", "allleft", "allright"):
            if owner is None or item.side != owner.side:
                return False
            if item is owner:
                return sel.include_self and self._sel_pred(sel, owner, item)
            if rel == "adjacent":
                if not _adjacent(owner.spec, item.spec):
                    return False
            elif rel in ("left", "allleft"):
                if item.spec.position >= owner.spec.position:
                    return False
                if rel == "left" and not self._nearest_ok(owner, item, -1, sel):
                    return False
            else:
                if item.spec.position <= owner.spec.position:
                    return False
                if rel == "right" and not self._nearest_ok(owner, item, 1, sel):
                    return False
        elif rel in ("leftmost", "rightmost"):
            pool = [i for i in self._pool(sel, own_idx) if self._sel_pred(sel, owner, i)]
            if sel.exclude_self and owner is not None:
                pool = [i for i in pool if i is not owner]
            if not pool:
                return False
            ex = max(pool, key=lambda i: i.spec.position) if rel == "rightmost" else min(pool, key=lambda i: i.spec.position)
            return ex is item
        if sel.exclude_self and owner is not None and item is owner:
            return False
        return self._sel_pred(sel, owner, item)

    def _nearest_ok(self, owner: _Item, item: _Item, sign: int, sel: Sel) -> bool:
        """``left``/``right``: alleen het dichtstbijzijnde item (dat aan de voorwaarde voldoet)."""
        best = None
        for i in self.sides[owner.side].items:
            if i.destroyed or i is owner or (i.spec.position - owner.spec.position) * sign <= 0:
                continue
            if not self._sel_pred(sel, owner, i):
                continue
            if best is None or abs(i.spec.position - owner.spec.position) < abs(best.spec.position - owner.spec.position):
                best = i
        return best is item

    def _sel_pred(self, sel: Sel, owner: _Item | None, item: _Item) -> bool:
        return sel.pred is None or bool(sel.pred(self, owner, item))

    def _sel_items(self, sel: Sel, own_idx: int, src: _Item | None, pick: bool = True) -> list[_Item]:
        if sel.rel == "source":
            return [self.tsrc] if self.tsrc is not None and not self.tsrc.destroyed and self._sel_pred(sel, src, self.tsrc) else []
        if sel.rel == "target":
            return [i for i in self.ttgt if not i.destroyed and self._sel_pred(sel, src, i)]
        pool = self._pool(sel, own_idx)
        out = [i for i in pool if self._sel_match(sel, src, i, own_idx)]
        if pick and out and (sel.count > 0 or sel.count_val is not None):
            n = sel.count
            if sel.count_val is not None:
                n = int(round(sel.count_val(self, own_idx, src, set())))
            if n > 0 and len(out) > n:
                out = self.rng.sample(out, n)
        return out

    def _prereqs_ok(self, prereqs: tuple, side_idx: int, src: _Item | None) -> bool:
        for pr in prereqs:
            if not pr(self, side_idx, src):
                return False
        return True

    def _item_attr_named(self, item: _Item, name: str, seen: set[tuple[int, str]] | None = None) -> float:
        side = self.sides[item.side]
        if name == "Flying":
            return 1.0 if item.flying else 0.0
        if name == "Heated":
            return 1.0 if item.heated else 0.0
        if name == "Chilled":
            return 1.0 if item.chilled else 0.0
        if name in ("Haste", "Slow", "Freeze"):
            return 1.0 if getattr(item, name.lower()) > 0 else 0.0
        if name == "CooldownMax":
            return float(item.spec.cooldown_ms)
        if name == "Ammo":
            return float(item.ammo)
        if name in ("TempoCost", "SellPrice", "BuyPrice"):
            return float(_num(item.spec.attrs.get(name)) or 0.0)
        if name == "AmmoMax":
            return float(item.spec.ammo_max)
        if name == "CritChance":
            return self._item_crit_pct(side, item, seen)
        if name == "Multicast":
            add, mult = self._item_attr_add_mult(side, item, "multicast", seen)
            return (item.spec.multicast + add) * mult
        for kind, attr in _KIND_ATTR_NAME.items():
            if attr == name:
                return self._item_attr_value(side, item, kind, seen)
        if name.startswith("Custom_"):
            key = name.lower()
            add, mult = self._item_attr_add_mult(side, item, key, seen)
            return (float(_num(item.spec.attrs.get(name)) or 0.0) + add) * mult
        return 0.0

    def _card_targets(self, src: _Item | None, own: _Side, eff: Effect) -> list[_Item]:
        if eff.sel is not None:
            sel = eff.sel
            if src is not None and eff.kind in ("slow", "freeze") and sel.count:
                add_t, mult_t = self._item_attr_add_mult(own, src, eff.kind + "_targets")
                sel = Sel(**{**sel.__dict__, "count": sel.count + int(round(add_t * mult_t))})
            items = self._sel_items(sel, 0 if own is self.sides[0] else 1, src)
            return [i for i in items if i.spec.cooldown_ms > 0 or eff.kind in ("destroy", "disable")]
        side_idx = 0 if own is self.sides[0] else 1
        # Slow/Freeze hit the enemy board; Haste/Charge/Reload the own board.
        target_side = self.sides[1 - side_idx] if eff.kind in ("slow", "freeze") else own
        cands = [i for i in target_side.items if i.spec.cooldown_ms > 0 and not i.destroyed]
        if eff.tag:
            cands = [i for i in cands if eff.tag in i.spec.tags]
        if eff.exclude_tag:
            cands = [i for i in cands if eff.exclude_tag not in i.spec.tags]
        if eff.state:
            cands = [i for i in cands if getattr(i, eff.state)]
        count = eff.count
        if src is not None and eff.kind in ("slow", "freeze"):
            add_targets, mult_targets = self._item_attr_add_mult(own, src, eff.kind + "_targets")
            count += int(round(add_targets * mult_targets))
        if src is not None and target_side is own:
            if eff.target == "self":
                return [src]
            if eff.exclude_self:
                cands = [i for i in cands if i is not src]
            if eff.target == "adjacent":
                return [i for i in cands if _adjacent(i.spec, src.spec)]
            if eff.target in ("left", "right"):
                sign = -1 if eff.target == "left" else 1
                side_c = [i for i in cands if (i.spec.position - src.spec.position) * sign > 0]
                if eff.nearest:  # "the item to the left": only the closest one
                    side_c.sort(key=lambda i: abs(i.spec.position - src.spec.position))
                    return side_c[:count]
                return side_c
        elif eff.target == "self":
            return []
        if eff.target == "all" or len(cands) <= count:
            return cands
        return self.rng.sample(cands, count)

    def _buff_targets(self, src: _Item | None, own: _Side, eff: Effect) -> list[_Item]:
        if eff.sel is not None:
            return self._sel_items(eff.sel, 0 if own is self.sides[0] else 1, src)
        items = [it for it in own.items if not it.destroyed]
        t = eff.target
        if t == "self":
            if src is not None and not src.destroyed:
                return [src]
            return items
        if t == "adjacent":
            return [it for it in items if src is not None and _adjacent(src.spec, it.spec)]
        if t == "adjacent_weapons":
            return [
                it
                for it in items
                if src is not None and _adjacent(src.spec, it.spec) and "Weapon" in it.spec.tags
            ]
        if t == "left":
            return [it for it in items if src is not None and it.spec.position < src.spec.position]
        if t == "right":
            return [it for it in items if src is not None and it.spec.position > src.spec.position]
        if t == "other":
            return [it for it in items if it is not src]
        if t == "leftmost":
            ex = self._extreme_item(own, rightmost=False)
            return [ex] if ex is not None else []
        if t == "rightmost":
            ex = self._extreme_item(own, rightmost=True)
            return [ex] if ex is not None else []
        if t == "weapons":
            items = [it for it in items if "Weapon" in it.spec.tags]
        elif t == "friends":
            items = [it for it in items if "Friend" in it.spec.tags]
        elif t == "food":
            items = [it for it in items if "Food" in it.spec.tags]
        elif t == "nonweapons":
            items = [it for it in items if "Weapon" not in it.spec.tags]
        elif t == "shield_items":
            items = [it for it in items if any(e.kind == "shield" for e in it.spec.on_use)]
        elif t == "heal_items":
            items = [it for it in items if any(e.kind == "heal" for e in it.spec.on_use)]
        elif t == "heal_shield_items":
            items = [it for it in items if any(e.kind in ("heal", "shield") for e in it.spec.on_use)]
        elif t == "burn_items":
            items = [it for it in items if any(e.kind == "burn" for e in it.spec.on_use)]
        if eff.tag:
            items = [it for it in items if eff.tag in it.spec.tags]
        if eff.exclude_tag:
            items = [it for it in items if eff.exclude_tag not in it.spec.tags]
        return items

    def _apply_buff(self, src: _Item | None, own: _Side, foe: _Side, eff: Effect) -> None:
        for it in self._buff_targets(src, own, eff):
            val = eff.amount
            if eff.val is not None:
                val = eff.val(self, 0 if own is self.sides[0] else 1, src, set())
            elif eff.per:
                val = self._per_amount(eff.per, eff.amount, own, it, foe, set())
            if eff.attr == "ammo_max":
                it.ammo += int(round(val * eff.sign))
                continue
            if eff.mode == "multiply":
                it.mult[eff.attr] = it.mult.get(eff.attr, 1.0) * val
            else:
                it.add[eff.attr] = it.add.get(eff.attr, 0.0) + val * eff.sign

    def _effect_base(self, own: _Side, foe: _Side, src: _Item | None, eff: Effect) -> float:
        if eff.val is not None:
            return eff.val(self, 0 if own is self.sides[0] else 1, src, set())
        if eff.per:
            return self._per_amount(eff.per, eff.amount, own, src, foe, set())
        if src is not None and (eff.kind in KINDS_PLAYER or eff.kind in ("charge", "haste", "slow", "freeze")):
            add, mult = self._item_attr_add_mult(own, src, eff.kind)
            return (eff.amount + add) * mult
        return eff.amount

    def _state_targets(self, src: _Item | None, own: _Side, eff: Effect) -> list[_Item]:
        """Targets for fly/heat: own items (also without cooldown) not yet in that state."""
        attr = "flying" if eff.kind == "fly" else "heated"
        if eff.sel is not None:
            return [i for i in self._sel_items(eff.sel, 0 if own is self.sides[0] else 1, src) if not getattr(i, attr)]
        cands = [i for i in own.items if not i.destroyed and not getattr(i, attr)]
        if src is None:
            return cands if eff.target == "all" else self.rng.sample(cands, min(eff.count, len(cands)))
        if eff.target == "self":
            return [i for i in cands if i is src]
        if eff.exclude_self:
            cands = [i for i in cands if i is not src]
        if eff.target == "adjacent":
            return [i for i in cands if _adjacent(i.spec, src.spec)]
        if eff.target in ("left", "right"):
            sign = -1 if eff.target == "left" else 1
            side_c = [i for i in cands if (i.spec.position - src.spec.position) * sign > 0]
            side_c.sort(key=lambda i: abs(i.spec.position - src.spec.position))
            return side_c[: eff.count]
        if len(cands) <= eff.count:
            return cands
        return self.rng.sample(cands, eff.count)

    def _gain_rage(self, side_idx: int, amount: float, depth: int) -> None:
        side = self.sides[side_idx]
        amount *= self._player_mult(side, "rage_mult")
        if amount <= 0:
            return
        side.rage += amount
        side.rage_gained += amount
        self._fire_event(side_idx, "rage", None, depth)
        side = self.sides[side_idx]
        guard = 0
        while side.rage >= self._rage_max(side) and guard < 4:
            side.rage -= self._rage_max(side)
            self._start_enrage(side_idx, depth)
            guard += 1

    def _start_enrage(self, side_idx: int, depth: int) -> None:
        side = self.sides[side_idx]
        side.enraged_remaining = self._enraged_duration(side)
        for it in side.items:
            it.slow = 0.0
            it.freeze = 0.0
        self._fire_event(side_idx, "enrage", None, depth)

    def _end_enrage(self, side_idx: int) -> None:
        side = self.sides[side_idx]
        side.enraged_remaining = 0.0
        self._fire_event(side_idx, "enrage_end", None, 0)

    def apply(self, src: _Item | None, side_idx: int, eff: Effect, crit: bool, depth: int) -> None:
        own = self.sides[side_idx]
        foe = self.sides[1 - side_idx]
        if eff.prereqs and not self._prereqs_ok(eff.prereqs, side_idx, src):
            return
        if eff.condition in ("heated", "chilled"):
            if src is None or not getattr(src, eff.condition):
                return
        elif eff.condition and not self._mod_cond(own, eff.condition):
            return
        k = eff.kind
        if k == "destroy":
            if src is not None and not src.destroyed:
                # eerst de "when destroyed"-triggers (het item telt dan nog mee), daarna pas uitschakelen
                self._fire_event(side_idx, "destroyed", src, depth)
                src.destroyed = True
            return
        if k == "buff":
            self._apply_buff(src, own, foe, eff)
            return
        if k == "cleanse":
            keep = max(0.0, 1.0 - eff.amount)
            own.burn *= keep
            own.poison *= keep
            return
        if k in ("burn_remove", "poison_remove"):
            amt = self._effect_base(own, foe, src, eff)
            if k == "burn_remove":
                own.burn = max(0.0, own.burn - amt)
            else:
                own.poison = max(0.0, own.poison - amt)
            return
        if k == "player_attr":
            amt = self._effect_base(own, foe, src, eff) * eff.sign
            if eff.attr == "max_hp":
                own.max_hp += amt
                own.hp += amt
            elif eff.attr == "regen_add":
                own.regen += amt
            elif eff.attr == "damage_taken_pct":
                own.padd["damage_taken_pct"] = own.padd.get("damage_taken_pct", 0.0) + amt
            return
        if k in ("disable", "forceuse", "fly_stop", "fly_toggle", "destroy_card"):
            for it in self._card_targets(src, own, eff) if k != "fly_stop" and k != "fly_toggle" else self._sel_items(eff.sel, side_idx, src):
                if k == "disable":
                    it.freeze = 1e9
                elif k == "forceuse":
                    if depth < MAX_TRIGGER_DEPTH and not it.destroyed:
                        self.use_item(it, depth + 1)
                elif k == "destroy_card":
                    if not it.destroyed:
                        self._fire_event(it.side, "destroyed", it, depth)
                        it.destroyed = True
                        self._fire_event(side_idx, "destruction", src, depth, [it])
                elif k == "fly_stop":
                    if it.flying:
                        it.flying = False
                        self._fire_event(it.side, "fly_stop", it, depth)
                else:  # fly_toggle
                    it.flying = not it.flying
                    self._fire_event(it.side, "fly_start" if it.flying else "fly_stop", it, depth)
            return
        if eff.cost is not None:
            cost = _call_val(eff.cost, self, side_idx, src)
            if own.tempo + 1e-9 < cost:
                return
            own.tempo -= cost
        amount = self._effect_base(own, foe, src, eff)
        if k == "rage":
            self._gain_rage(side_idx, amount, depth)
            return
        if k == "tempo":
            own.tempo += amount
            return
        if crit and k in KINDS_PLAYER:
            cd, cdm = (0.0, 1.0) if src is None else self._item_attr_add_mult(own, src, "crit_damage")
            amount *= 2.0 + (cd * cdm) / 100.0
        victims: list[_Side] = []
        if k in KINDS_PLAYER:
            on = eff.on or ("foe" if k in ("damage", "burn", "poison") else "self")
            if on in ("foe", "both"):
                victims.append(foe)
            if on in ("self", "both"):
                victims.append(own)
        targets: list[_Item] | None = None
        if k == "damage":
            for victim in victims:
                dealt = self._damage(victim, amount)
                if src is not None and self._item_has_lifesteal(own, src):
                    self._heal(own, amount)
                if dealt > 0:
                    v_idx = 0 if victim is self.sides[0] else 1
                    self._fire_event(v_idx, "hp_loss", None, depth)
                    self._fire_event(1 - v_idx, "foe_hp_loss", None, depth)
        elif k == "shield":
            if eff.per_item_attr == "chilled":
                chilled = sum(1 for i in own.items if i.chilled and not i.destroyed)
                amount *= chilled
            for victim in victims:
                victim.shield += amount
        elif k == "burn":
            for victim in victims:
                victim.burn += amount
        elif k == "poison":
            for victim in victims:
                victim.poison += amount
        elif k == "heal":
            for victim in victims:
                self._heal(victim, amount)
                self._fire_event(0 if victim is self.sides[0] else 1, "hp_gain", None, depth)
        elif k == "regen":
            for victim in victims:
                victim.regen += amount
        elif k in ("fly", "heat"):
            for it in self._state_targets(src, own, eff):
                if k == "heat":
                    it.heated = True
                else:
                    it.flying = True
                    self._fire_event(side_idx, "fly_start", it, depth)
        elif k == "chill":
            if eff.sel is not None:
                cands = [i for i in self._sel_items(eff.sel, side_idx, src) if not i.chilled]
            else:
                cands = [i for i in own.items if i is not src and not i.chilled and not i.destroyed]
                if cands and eff.target != "all" and len(cands) > eff.count:
                    cands = self.rng.sample(cands, eff.count)
            for it in cands:
                it.chilled = True
        else:
            secs = amount / 1000.0
            targets = self._card_targets(src, own, eff)
            for it in targets:
                if k == "haste":
                    gained = it.haste <= 0
                    it.haste += secs
                elif k == "slow":
                    gained = it.slow <= 0
                    red, mred = self._item_attr_add_mult(self.sides[it.side], it, "slow_reduction")
                    it.slow += secs * max(0.0, 1.0 - min(100.0, red * mred) / 100.0)
                elif k == "freeze":
                    gained = it.freeze <= 0
                    red, mred = self._item_attr_add_mult(self.sides[it.side], it, "freeze_reduction")
                    it.freeze += secs * max(0.0, 1.0 - min(100.0, red * mred) / 100.0)
                elif k == "charge":
                    gained = False
                    it.remaining = max(0.0, it.remaining - secs)
                else:  # reload
                    gained = False
                    it.ammo = it.spec.ammo_max
                    self._fire_event(it.side, "ammo_gain", it, depth)
                if gained:
                    self._fire_event(it.side, k + "_gain", it, depth)
        if k in KINDS_PLAYER and eff.on in ("self", "both") and own in victims:
            self._fire_event(side_idx, k + "_self", src, depth)
        self._fire_event(side_idx, k, src, depth, targets)

    @staticmethod
    def _has_tag(item: _Item, tag: str) -> bool:
        """Static card tag, or ("@Flying"/"@Heated") the item's current combat state."""
        if tag.startswith("@"):
            return bool(getattr(item, tag[1:].lower(), False))
        return tag in item.spec.tags

    def _fire_event(
        self, side_idx: int, event: str, src: _Item | None, depth: int, targets: list[_Item] | None = None
    ) -> None:
        if depth >= MAX_TRIGGER_DEPTH:
            return
        side = self.sides[side_idx]
        for owner, trg in side.triggers:
            ev = trg.event
            if trg.sel is not None:
                # gestructureerde trigger: gebeurtenis moet overeenkomen en het veroorzakende item aan de selectie voldoen
                if ev != event:
                    continue
                if trg.sel.rel == "self":
                    if src is None or src is not owner:
                        continue
                elif src is not None:
                    if not self._sel_match(trg.sel, owner, src, side_idx):
                        continue
                if targets is not None and not targets and event in KINDS_CARD:
                    continue  # actie trof niets: geen "performed"-gebeurtenis
                if trg.tsel is not None:
                    if not targets or not any(self._sel_match(trg.tsel, owner, t, side_idx) for t in targets):
                        continue
                if owner is not None and owner.destroyed and event != "destroyed":
                    continue
                if trg.once:
                    if id(trg) in side.fired_once:
                        continue
                    side.fired_once.add(id(trg))
                prev_src, prev_tgt = self.tsrc, self.ttgt
                self.tsrc, self.ttgt = src, list(targets or [])
                for eff in [trg.effect] + list(trg.extra_effects):
                    self.apply(owner, side_idx, eff, False, depth + 1)
                self.tsrc, self.ttgt = prev_src, prev_tgt
                continue
            if event == "use":
                if ev != "use" or src is None:
                    continue
                if trg.tag and not self._has_tag(src, trg.tag):
                    continue
                if trg.tags_any and not any(self._has_tag(src, t) for t in trg.tags_any):
                    continue
                if trg.exclude_tag and trg.exclude_tag in src.spec.tags:
                    continue
                if trg.size and src.spec.size not in trg.size.split("|"):
                    continue
                if owner is not None:
                    if trg.scope == "self" and src is not owner:
                        continue
                    if trg.scope in ("other", "adjacent", "left", "right") and src is owner:
                        continue
                    if trg.scope == "adjacent" and not _adjacent(src.spec, owner.spec):
                        continue
                    if trg.scope == "left" and not src.spec.position < owner.spec.position:
                        continue
                    if trg.scope == "right" and not src.spec.position > owner.spec.position:
                        continue
            elif event == "enemy_use":
                if ev != "enemy_use":
                    continue
            elif event == "destroyed":
                if ev != "destroyed" or owner is not src:
                    continue
            elif event in ("enrage", "enrage_end", "rage"):
                if ev != event:
                    continue
            elif event not in ev.split("|"):
                continue
            if owner is not None and owner.destroyed and event != "destroyed":
                continue
            if trg.once:
                if id(trg) in side.fired_once:
                    continue
                side.fired_once.add(id(trg))
            for eff in [trg.effect] + list(trg.extra_effects):
                self.apply(owner, side_idx, eff, False, depth + 1)

    def use_item(self, it: _Item, depth: int = 0) -> None:
        sp = it.spec
        side = self.sides[it.side]
        add_mc, mult_mc = self._item_attr_add_mult(side, it, "multicast")
        multicast = max(1, int(round((sp.multicast + add_mc) * mult_mc)))
        for _ in range(multicast):
            if it.destroyed:
                break
            if sp.ammo_max and it.ammo <= 0:
                break
            if sp.ammo_max:
                it.ammo -= 1
                self._fire_event(it.side, "ammo_loss", it, depth)
            self._fire_event(it.side, "before_use", it, depth)
            it.uses += 1
            crit_points = sp.crit_chance * 100.0
            if sp.first_uses_crit_count and it.uses <= sp.first_uses_crit_count:
                crit_points += sp.first_uses_crit_chance * 100.0
            add_c, mult_c = self._item_attr_add_mult(side, it, "crit")
            chance = max(0.0, min(1.0, (crit_points + add_c) * mult_c / 100.0))
            crit = chance > 0 and self.rng.random() < chance
            for eff in sp.on_use:
                if it.destroyed:
                    break
                self.apply(it, it.side, eff, crit, depth)
            if crit:
                self._fire_event(it.side, "crit", it, depth)
            self._fire_event(it.side, "use", it, depth)
            self._fire_event(1 - it.side, "enemy_use", None, depth)
        if not it.destroyed:
            it.remaining = sp.cooldown_ms / 1000.0

    def pulse(self, n: int) -> None:
        for s in self.sides:
            if s.burn > 0:
                b = s.burn
                if s.shield > 0:
                    absorbed = min(s.shield, b * BURN_SHIELD_FACTOR)
                    s.shield -= absorbed
                    s.hp -= max(0.0, b - absorbed / BURN_SHIELD_FACTOR)
                else:
                    s.hp -= b
                s.burn = max(0.0, s.burn - 1.0)
            if n % 2 == 0:
                if s.poison > 0:
                    s.hp -= s.poison
                if s.regen > 0:
                    s.hp = min(s.max_hp, s.hp + s.regen)
        if self.t >= SANDSTORM_START_S:
            self.storm_pulses += 1
            dmg = SANDSTORM_GROWTH * self.storm_pulses
            for s in self.sides:
                self._damage(s, dmg)

    def dead(self) -> bool:
        return self.sides[0].hp <= 0 or self.sides[1].hp <= 0

    def run(self) -> tuple[int, float, float]:
        """Return (outcome, duration, player_hp): outcome 1=win, 0=loss, -1=draw."""
        for idx in (0, 1):
            self._fire_event(idx, "fight_start", None, 0)
        side_items = [(side, it) for side in self.sides for it in side.items]
        next_pulse = PULSE_S
        pulse_n = 0
        p_side, m_side = self.sides
        while p_side.hp > 0 and m_side.hp > 0 and self.t < MAX_FIGHT_S:
            # next event: pulse, item ready, or a status/enrage ending (changes rates)
            dt = next_pulse - self.t
            live: list[tuple[_Side, _Item, float]] = []
            for side, it in side_items:
                if not it.active():
                    continue
                r = self._item_rate(side, it)
                live.append((side, it, r))
                if r > 0:
                    w = it.remaining / r
                    if w < dt:
                        dt = w
                if it.haste > 0 and it.haste < dt:
                    dt = it.haste
                if it.slow > 0 and it.slow < dt:
                    dt = it.slow
                if it.freeze > 0 and it.freeze < dt:
                    dt = it.freeze
            for side in self.sides:
                if side.enraged_remaining > 0 and side.enraged_remaining < dt:
                    dt = side.enraged_remaining
            if dt < 0.0:
                dt = 0.0
            ready: list[_Item] = []
            for _, it, r in live:
                it.remaining -= dt * r
                if it.haste > 0:
                    it.haste = max(0.0, it.haste - dt)
                if it.slow > 0:
                    it.slow = max(0.0, it.slow - dt)
                if it.freeze > 0:
                    it.freeze = max(0.0, it.freeze - dt)
                if it.remaining <= 1e-9:
                    ready.append(it)
            self.t += dt
            for idx, side in enumerate(self.sides):
                if side.enraged_remaining > 0:
                    side.enraged_remaining = max(0.0, side.enraged_remaining - dt)
                    if side.enraged_remaining <= 1e-9:
                        self._end_enrage(idx)
            if self.dead():
                break
            for it in ready:
                if it.active():
                    self.use_item(it)
                    if self.dead():
                        break
            if self.dead():
                break
            if self.t >= next_pulse - 1e-9:
                pulse_n += 1
                self.pulse(pulse_n)
                next_pulse += PULSE_S
        p, m = self.sides
        if m.hp <= 0 and p.hp > 0:
            outcome = 1
        elif p.hp <= 0 and m.hp > 0:
            outcome = 0
        else:
            outcome = -1
        return outcome, self.t, max(0.0, p.hp)


def _is_deterministic(*specs: CombatantSpec) -> bool:
    for spec in specs:
        trig = list(spec.triggers)
        if any(mod.attr == "crit" for mod in getattr(spec, "mods", [])):
            return False
        for it in spec.items:
            base = it.crit_chance
            if 0 < base < 1:
                return False
            if it.first_uses_crit_count and 0 < min(1.0, base + it.first_uses_crit_chance) < 1:
                return False
            if any(mod.attr == "crit" for mod in getattr(it, "mods", [])):
                return False
            trig.extend(it.triggers)
            effects = list(it.on_use)
            for t in it.triggers:
                effects.append(t.effect)
                effects.extend(t.extra_effects)
            for eff in effects:
                if eff.kind == "buff" and eff.attr == "crit":
                    return False
                if eff.kind in KINDS_CARD and eff.target == "random":
                    return False
                if eff.sel is not None and (eff.sel.count or eff.sel.count_val is not None):
                    return False
        for t in trig:
            for eff in [t.effect] + list(t.extra_effects):
                if eff.kind == "buff" and eff.attr == "crit":
                    return False
                if eff.kind in KINDS_CARD and eff.target == "random":
                    return False
                if eff.sel is not None and (eff.sel.count or eff.sel.count_val is not None):
                    return False
    return True


def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def simulate(
    player: CombatantSpec,
    monster: CombatantSpec,
    runs: int = 200,
    seed: int | None = None,
    time_budget_ms: float | None = 180.0,
    min_runs: int = 40,
    ci_width: float = 0.1,
) -> SimResult:
    """Monte Carlo simulation of ``player`` vs ``monster``.

    A board without randomness (no crit, no random targets) is simulated once.
    After ``min_runs`` the loop stops as soon as the 95% Wilson interval is narrower
    than ``ci_width`` (one-sided fights converge fast); ``time_budget_ms`` optionally
    caps wall time. ``SimResult.runs`` reports the actual count.
    """
    t0 = time.perf_counter()
    rng = random.Random(seed)
    deterministic = _is_deterministic(player, monster)
    n_target = 1 if deterministic else max(1, int(runs))
    wins = draws = done = 0
    dur_sum = hp_sum = 0.0
    for _ in range(n_target):
        outcome, dur, hp = _Fight(player, monster, rng).run()
        done += 1
        wins += outcome == 1
        draws += outcome == -1
        dur_sum += dur
        hp_sum += hp if outcome == 1 else 0.0
        if time_budget_ms is not None and (time.perf_counter() - t0) * 1000.0 > time_budget_ms:
            break
        if done >= min_runs and done < n_target:
            lo, hi = wilson_interval(wins, done)
            if hi - lo < ci_width:
                break
    win_rate = wins / done
    if deterministic:
        lo = hi = float(wins)
    else:
        lo, hi = wilson_interval(wins, done)
        # The Wilson bounds converge to the sample proportion; keep the reported
        # interval containing it despite float rounding at 0/1.
        lo = min(lo, win_rate)
        hi = max(hi, win_rate)
    unsupported: dict[str, int] = {}
    for spec in (player, monster):
        for k, v in spec.unsupported.items():
            unsupported[k] = unsupported.get(k, 0) + v
    return SimResult(
        win_rate=win_rate,
        ci_low=lo,
        ci_high=hi,
        avg_duration=dur_sum / done,
        avg_hp_left=hp_sum / done,
        runs=done,
        wins=wins,
        draws=draws,
        deterministic=deterministic,
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        unsupported_effects=unsupported,
    )


# ---------------------------------------------------------------------------
# Calibration against RunState.combat_history
# ---------------------------------------------------------------------------


def calibrate(history: Iterable[dict[str, Any]], gamedata: "GameData", runs: int = 200, seed: int = 1) -> dict[str, Any]:
    """Compare predictions with real fight outcomes (PvE fights with known cards).

    Returns per-fight rows plus Brier score and accuracy (prediction >= 0.5 vs won).
    """
    rows: list[dict[str, Any]] = []
    for fight in history:
        if fight.get("combat_type") not in (None, "PVE"):
            continue
        player = from_combat_record(fight, gamedata, "player")
        monster = from_combat_record(fight, gamedata, "opponent")
        if not player.items or not monster.items:
            continue
        res = simulate(player, monster, runs=runs, seed=seed)
        won = bool(fight.get("won"))
        rows.append(
            {
                "opponent": fight.get("opponent_name"),
                "day": fight.get("day"),
                "won": won,
                "predicted": round(res.win_rate, 3),
                "duration_real": fight.get("duration_s"),
                "duration_sim": round(res.avg_duration, 1),
                "unsupported": len(res.unsupported_effects),
            }
        )
    n = len(rows)
    brier = sum((r["predicted"] - (1.0 if r["won"] else 0.0)) ** 2 for r in rows) / n if n else None
    acc = sum((r["predicted"] >= 0.5) == r["won"] for r in rows) / n if n else None
    return {"fights": n, "brier": brier, "accuracy": acc, "rows": rows}


def _main(argv: list[str]) -> int:
    """``python -m backend.combat_sim calibrate [file.json|http://127.0.0.1:8765/api/combat-log]``."""
    if not argv or argv[0] != "calibrate":
        print(_main.__doc__)
        return 2
    src = argv[1] if len(argv) > 1 else "http://127.0.0.1:8765/api/combat-log"
    if src.startswith("http"):
        import urllib.request

        with urllib.request.urlopen(src, timeout=10) as resp:  # noqa: S310 - local backend
            data = json.loads(resp.read().decode("utf-8"))
    else:
        with open(src, encoding="utf-8") as fh:
            data = json.load(fh)
    history = data.get("history", data) if isinstance(data, dict) else data
    from backend import config
    from backend.gamedata import GameData

    report = calibrate(history, GameData(config.GAME_DATA_DB))
    for r in report["rows"]:
        print(
            f"dag {r['day']:>2} {str(r['opponent'])[:28]:<28} "
            f"echt={'W' if r['won'] else 'V'} voorspeld={r['predicted']:.0%} "
            f"duur {r['duration_real']}s/{r['duration_sim']}s  niet-ondersteund={r['unsupported']}"
        )
    print(f"Gevechten: {report['fights']}  Brier: {report['brier']}  Nauwkeurigheid: {report['accuracy']}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
