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
* Effects are derived from the resolved tooltips of ``gamedata.CardItem`` /
  ``SkillCard`` plus the tier attributes (``DamageAmount``, ``HasteTargets`` ...).
  Supported: on-use actions, "When you <event>, <action>" triggers,
  "When this is destroyed, <action>" + "Destroy this" (self-destroying items),
  "At the start of each fight, <action>", "Heated:/Chilled:" conditional lines,
  "Shield X for each Chilled item you have", "Deal Damage equal to this item's
  Shield" and "This has +X% Crit Chance for its first N use(s) each fight".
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
from typing import TYPE_CHECKING, Any, Iterable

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

_TIER_ORDER = ("Bronze", "Silver", "Gold", "Diamond", "Legendary")

# ---------------------------------------------------------------------------
# Specs (the interface shared with the monster-data task and the optimizer)
# ---------------------------------------------------------------------------

KINDS_PLAYER = ("damage", "shield", "burn", "poison", "heal", "regen")
KINDS_CARD = ("haste", "slow", "freeze", "charge", "reload", "chill")


@dataclass
class Effect:
    """One action. ``target`` for card actions: self|adjacent|all|random|left|right."""

    kind: str  # damage|shield|burn|poison|heal|regen|haste|slow|freeze|charge|reload|chill|destroy
    amount: float  # HP-ish amount, or milliseconds for haste/slow/freeze/charge
    target: str = "self"
    count: int = 1
    exclude_self: bool = False
    tag: str = ""  # optional tag filter for card targets
    per_item_attr: str = ""  # "chilled": amount per own item carrying that combat attribute


@dataclass
class Trigger:
    """``When you <event>, <effect>``. ``event``: use|fight_start|<kind>|crit."""

    event: str
    effect: Effect
    scope: str = "any"  # use-events: any|adjacent|left|right|other|self
    tag: str = ""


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


@dataclass
class CombatantSpec:
    name: str
    max_hp: int
    shield: float = 0.0
    regen: float = 0.0
    items: list[ItemSpec] = field(default_factory=list)
    triggers: list[Trigger] = field(default_factory=list)  # from skills
    skills: list[str] = field(default_factory=list)  # titles, informational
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
_TARGETS_ATTR = {
    "haste": "HasteTargets",
    "slow": "SlowTargets",
    "freeze": "FreezeTargets",
    "charge": "ChargeTargets",
    "reload": "ReloadTargets",
}
_ACTION_RE = re.compile(
    r"^(deal|shield|burn|poison|heal|regen|haste|slow|freeze|charge|reload|chill|destroy)\b(.*)$",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_SECONDS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*s(?:econds?|econd\(s\))?\b", re.IGNORECASE)
_TRIGGER_RE = re.compile(r"^when (?:you|your items?) (.+?),\s*(.+)$", re.IGNORECASE)
_DESTROY_TRIGGER_RE = re.compile(r"^when this is destroyed,\s*(.+)$", re.IGNORECASE)
_START_RE = re.compile(r"^at the start of (?:each|the|every) (?:fight|combat),?\s*(.+)$", re.IGNORECASE)
_SLOT_COND_RE = re.compile(r"^(heated|chilled):\s*(.+)$", re.IGNORECASE)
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


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def parse_action(text: str, attrs: dict[str, Any] | None = None, tags: Iterable[str] = ()) -> Effect | None:
    """Parse one imperative tooltip sentence ("Deal 20 Damage", "Haste adjacent items 1s")."""
    attrs = attrs or {}
    s = text.strip().rstrip(".")
    m = _ACTION_RE.match(s)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    rest_l = rest.lower()
    if verb == "destroy":
        return Effect(kind="destroy", amount=0.0, target="self") if rest_l in ("this", "it") else None
    if verb == "chill":
        if rest_l != "another item":
            return None
        return Effect(kind="chill", amount=0.0, target="random", exclude_self=True)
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
    if "equal to" in rest_l or "for each" in rest_l or "{" in rest:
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
            return None  # "Shield equal to ...", "Burn the enemy ..." etc.
        nm = _NUM_RE.search(rest)
        amount = attr_v or (float(nm.group(1)) if nm else None)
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
    if re.match(r"^(this|it)\b", rest_l):
        target = "self"
    elif "adjacent" in rest_l:
        target = "adjacent"
    elif "to the left" in rest_l or "on the left" in rest_l:
        target = "left"
    elif "to the right" in rest_l or "on the right" in rest_l:
        target = "right"
    elif re.search(r"\b(all|your)\b.*\bitems\b", rest_l) or rest_l.startswith("all "):
        target = "all"
    else:
        target = "random"
    tag = ""
    for t in tags:
        if re.search(rf"\b{re.escape(t.lower())}s?\b", rest_l):
            tag = t
            break
    return Effect(kind=kind, amount=float(amount), target=target, count=max(1, count), exclude_self=exclude_self, tag=tag)


def parse_trigger(text: str, attrs: dict[str, Any] | None = None, tags: Iterable[str] = ()) -> Trigger | None:
    s = text.strip().rstrip(".")
    m = _START_RE.match(s)
    if m:
        eff = parse_action(m.group(1), attrs, tags)
        return Trigger(event="fight_start", effect=eff) if eff else None
    m = _DESTROY_TRIGGER_RE.match(s)
    if m:
        eff = parse_action(m.group(1), attrs, tags)
        return Trigger(event="destroyed", effect=eff, scope="self") if eff else None
    m = _TRIGGER_RE.match(s)
    if not m:
        return None
    cond = m.group(1).strip().lower()
    eff = parse_action(m.group(2), attrs, tags)
    if eff is None:
        return None
    if cond.startswith("use ") or cond.startswith("use"):
        what = cond[3:].strip()
        if "enemy" in what or "any player" in what:
            return None
        scope = "any"
        if "adjacent" in what:
            scope = "adjacent"
        elif "to the left" in what:
            scope = "left"
        elif "to the right" in what:
            scope = "right"
        elif re.search(r"\b(another|other)\b", what):
            scope = "other"
        elif what in ("this", "it"):
            scope = "self"
        tag = ""
        for t in tags:
            if re.search(rf"\b{re.escape(t.lower())}s?\b", what):
                tag = t
                break
        if scope == "any" and not tag and not re.match(r"^(an?|any) item$", what):
            return None
        return Trigger(event="use", effect=eff, scope=scope, tag=tag)
    words = [w.strip() for w in re.split(r"\s+or\s+|,", cond) if w.strip()]
    events = [_EVENT_WORDS.get(w.split()[0]) for w in words]
    if not events or any(e is None for e in events) or any(len(w.split()) > 1 for w in words):
        return None
    if len(events) == 1:
        return Trigger(event=events[0], effect=eff)
    return Trigger(event="|".join(events), effect=eff)


def _classify_line(
    line: str,
    attrs: dict[str, Any],
    tags: Iterable[str],
    slot_effect: str,
    on_use: list[Effect] | None,
    triggers: list[Trigger],
) -> bool:
    """Parse one tooltip line into ``on_use``/``triggers``; return False if unsupported."""
    s = line.strip()
    if not s:
        return True
    m = _SLOT_COND_RE.match(s)
    if m:
        if m.group(1).lower() != (slot_effect or "").lower():
            return True  # condition not met: effect inactive, not "unsupported"
        s = m.group(2)
    if s.lower().startswith(("when ", "at the start")):
        trg = parse_trigger(s, attrs, tags)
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
    first_crit_chance = 0.0
    first_crit_uses = 0
    for line in card.tooltips:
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
        if not _classify_line(clean, attrs, tags, slot_effect, on_use if cooldown > 0 else None, triggers):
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
    )


def _skill_triggers(skill: Any, unsupported: dict[str, int], tags: Iterable[str]) -> list[Trigger]:
    out: list[Trigger] = []
    for line in skill.tooltips:
        if not _classify_line(line, {}, tags, "", None, out):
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
    titles: list[str] = []
    for sid in skill_ids:
        sk = _lookup_skill(gamedata, sid) if sid else None
        if sk is None:
            continue
        titles.append(sk.title)
        triggers.extend(_skill_triggers(sk, unsupported, tags))
    return CombatantSpec(
        name=name, max_hp=max(1, int(max_hp)), items=specs, triggers=triggers, skills=titles, unsupported=unsupported
    )


# ---------------------------------------------------------------------------
# Adapters
# ---------------------------------------------------------------------------


def from_run_state(run_state: Any, gamedata: "GameData") -> CombatantSpec:
    """Player combatant from the live ``RunState`` (board, tiers, enchantments, skills, HP)."""
    hp = run_state.health_max or run_state.health or DEFAULT_PLAYER_HP
    items = [(o.template_id, o.tier, o.enchantment, o.socket) for o in run_state.board]
    skills = [str(s.get("template_id") or "") for s in run_state.skills]
    return _build_combatant(
        run_state.hero or "Speler", hp, gamedata, items, skills, dict(run_state.slot_effects)
    )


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
        "destroyed", "chilled",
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

    def rate(self) -> float:
        if self.freeze > 0:
            return 0.0
        h, s = self.haste > 0, self.slow > 0
        if h and not s:
            return 2.0
        if s and not h:
            return 0.5
        return 1.0

    def active(self) -> bool:
        return (
            not self.destroyed
            and self.spec.cooldown_ms > 0
            and (self.spec.ammo_max == 0 or self.ammo > 0)
        )


class _Side:
    __slots__ = ("spec", "hp", "max_hp", "shield", "burn", "poison", "regen", "items", "triggers")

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


def _adjacent(a: ItemSpec, b: ItemSpec) -> bool:
    return a.position + a.slots == b.position or b.position + b.slots == a.position


class _Fight:
    def __init__(self, player: CombatantSpec, monster: CombatantSpec, rng: random.Random) -> None:
        self.rng = rng
        self.sides = (_Side(player, 0), _Side(monster, 1))
        self.t = 0.0
        self.storm_pulses = 0

    # -- player-level effects ------------------------------------------------
    def _damage(self, target: _Side, amount: float) -> float:
        absorbed = min(target.shield, amount)
        target.shield -= absorbed
        rest = amount - absorbed
        target.hp -= rest
        return rest

    def _heal(self, side: _Side, amount: float) -> None:
        side.hp = min(side.max_hp, side.hp + amount)
        side.burn = max(0.0, side.burn - side.burn * HEAL_CLEANSE)
        side.poison = max(0.0, side.poison - side.poison * HEAL_CLEANSE)

    def _card_targets(self, src: _Item | None, own: _Side, eff: Effect) -> list[_Item]:
        side_idx = 0 if own is self.sides[0] else 1
        # Slow/Freeze hit the enemy board; Haste/Charge/Reload the own board.
        target_side = self.sides[1 - side_idx] if eff.kind in ("slow", "freeze") else own
        cands = [i for i in target_side.items if i.spec.cooldown_ms > 0 and not i.destroyed]
        if eff.tag:
            cands = [i for i in cands if eff.tag in i.spec.tags]
        if src is not None and target_side is own:
            if eff.target == "self":
                return [src]
            if eff.exclude_self:
                cands = [i for i in cands if i is not src]
            if eff.target == "adjacent":
                return [i for i in cands if _adjacent(i.spec, src.spec)]
            if eff.target == "left":
                return [i for i in cands if i.spec.position < src.spec.position]
            if eff.target == "right":
                return [i for i in cands if i.spec.position > src.spec.position]
        elif eff.target == "self":
            return []
        if eff.target == "all" or len(cands) <= eff.count:
            return cands
        return self.rng.sample(cands, eff.count)

    def apply(self, src: _Item | None, side_idx: int, eff: Effect, crit: bool, depth: int) -> None:
        own = self.sides[side_idx]
        foe = self.sides[1 - side_idx]
        k = eff.kind
        if k == "destroy":
            if src is not None and not src.destroyed:
                src.destroyed = True
                self._fire_event(side_idx, "destroyed", src, depth)
            return
        amount = eff.amount * (2.0 if crit and eff.kind in KINDS_PLAYER else 1.0)
        if k == "damage":
            self._damage(foe, amount)
            if src is not None and src.spec.lifesteal:
                self._heal(own, amount)
        elif k == "shield":
            if eff.per_item_attr == "chilled":
                chilled = sum(1 for i in own.items if i.chilled and not i.destroyed)
                amount *= chilled
            own.shield += amount
        elif k == "burn":
            foe.burn += amount
        elif k == "poison":
            foe.poison += amount
        elif k == "heal":
            self._heal(own, amount)
        elif k == "regen":
            own.regen += amount
        elif k == "chill":
            cands = [i for i in own.items if i is not src and not i.chilled and not i.destroyed]
            if cands:
                if eff.target != "all" and len(cands) > eff.count:
                    cands = self.rng.sample(cands, eff.count)
                for it in cands:
                    it.chilled = True
        else:
            secs = amount / 1000.0
            for it in self._card_targets(src, own, eff):
                if k == "haste":
                    it.haste += secs
                elif k == "slow":
                    it.slow += secs
                elif k == "freeze":
                    it.freeze += secs
                elif k == "charge":
                    it.remaining = max(0.0, it.remaining - secs)
                elif k == "reload":
                    it.ammo = it.spec.ammo_max
        self._fire_event(side_idx, k, src, depth)

    def _fire_event(self, side_idx: int, event: str, src: _Item | None, depth: int) -> None:
        if depth >= MAX_TRIGGER_DEPTH:
            return
        for owner, trg in self.sides[side_idx].triggers:
            ev = trg.event
            if event == "use":
                if ev != "use" or src is None:
                    continue
                if trg.tag and trg.tag not in src.spec.tags:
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
            elif event == "destroyed":
                if owner is not src:
                    continue
            elif event not in ev.split("|"):
                continue
            if owner is not None and owner.destroyed and event != "destroyed":
                continue
            self.apply(owner, side_idx, trg.effect, False, depth + 1)

    def use_item(self, it: _Item) -> None:
        sp = it.spec
        for _ in range(sp.multicast):
            if it.destroyed:
                break
            if sp.ammo_max and it.ammo <= 0:
                break
            if sp.ammo_max:
                it.ammo -= 1
            it.uses += 1
            chance = sp.crit_chance
            if sp.first_uses_crit_count and it.uses <= sp.first_uses_crit_count:
                chance = min(1.0, chance + sp.first_uses_crit_chance)
            crit = chance > 0 and self.rng.random() < chance
            for eff in sp.on_use:
                if it.destroyed:
                    break
                self.apply(it, it.side, eff, crit, 0)
            if crit:
                self._fire_event(it.side, "crit", it, 0)
            self._fire_event(it.side, "use", it, 0)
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
        items = [i for s in self.sides for i in s.items]
        next_pulse = PULSE_S
        pulse_n = 0
        p_side, m_side = self.sides
        while p_side.hp > 0 and m_side.hp > 0 and self.t < MAX_FIGHT_S:
            # next event: pulse, item ready, or a status ending (changes rates)
            dt = next_pulse - self.t
            live = [(it, it.rate()) for it in items if it.active()]
            for it, r in live:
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
            if dt < 0.0:
                dt = 0.0
            ready = []
            for it, r in live:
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
        for it in spec.items:
            base = it.crit_chance
            if 0 < base < 1:
                return False
            if it.first_uses_crit_count and 0 < min(1.0, base + it.first_uses_crit_chance) < 1:
                return False
            trig.extend(it.triggers)
            for eff in it.on_use:
                if eff.kind in KINDS_CARD and eff.target == "random":
                    return False
        if any(t.effect.kind in KINDS_CARD and t.effect.target == "random" for t in trig):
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
    if deterministic:
        lo = hi = float(wins)
    else:
        lo, hi = wilson_interval(wins, done)
    unsupported: dict[str, int] = {}
    for spec in (player, monster):
        for k, v in spec.unsupported.items():
            unsupported[k] = unsupported.get(k, 0) + v
    return SimResult(
        win_rate=wins / done,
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
