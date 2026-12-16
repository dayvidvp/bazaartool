"""Read-only GameData.db loader and positional/synergy rule extractor."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SIZE_TO_SLOTS = {"Small": 1, "Medium": 2, "Large": 3}
TIER_ORDER = ("Bronze", "Silver", "Gold", "Diamond", "Legendary")
ENCHANTMENT_NAMES: tuple[str, ...] = (
    "Fiery",
    "Icy",
    "Heavy",
    "Turbo",
    "Shielded",
    "Restorative",
    "Toxic",
    "Mossy",
    "Obsidian",
    "Deadly",
    "Shiny",
    "Radiant",
    "Golden",
    "Ethereal",
    "Mystical",
    "Tiny",
)
_ENCHANTMENT_LOWER = {e.lower(): e for e in ENCHANTMENT_NAMES}


def normalize_enchantment(name: str | None) -> str:
    if not name:
        return ""
    return _ENCHANTMENT_LOWER.get(str(name).strip().lower(), "")


SLOT_EFFECT_NAMES: tuple[str, ...] = (
    "Heated",
    "Chilled",
    "Note_A",
    "Note_B",
    "Note_C",
    "Note_D",
    "Note_E",
    "Note_F",
    "Note_G",
)
SLOT_EFFECT_LABELS: dict[str, str] = {
    "Heated": "🔥 Heated",
    "Chilled": "❄️ Chilled",
    "Note_A": "🎵 A · Weapon",
    "Note_B": "🎵 B · Burn",
    "Note_C": "🎵 C · Slow",
    "Note_D": "🎵 D · Shield",
    "Note_E": "🎵 E · Heal/Regen",
    "Note_F": "🎵 F · Haste",
    "Note_G": "🎵 G · Tempo",
}
_SLOT_EFFECT_LOWER: dict[str, str] = {
    **{k.lower(): k for k in SLOT_EFFECT_NAMES},
    "stove": "Heated",
    "cooler": "Chilled",
}


def normalize_slot_effect(name: str | None) -> str:
    if not name:
        return ""
    return _SLOT_EFFECT_LOWER.get(str(name).strip().lower(), "")

_HELPFUL_ACTIONS = {
    "TActionCardCharge",
    "TActionCardHaste",
    "TActionCardReload",
    "TActionCardFlyingStart",
    "TActionCardUpgrade",
    "TActionPlayerShieldApply",
    "TActionPlayerHeal",
    "TActionPlayerRegenApply",
    "TActionPlayerDamage",
    "TActionPlayerBurnApply",
    "TActionPlayerPoisonApply",
    "TActionPlayerRageApply",
}

_HARMFUL_ACTIONS = {
    "TActionCardSlow",
    "TActionCardFreeze",
    "TActionCardDisable",
    "TActionCardDestroy",
}

_NON_COMBAT_TRIGGERS = {
    "TTriggerOnEncounterSelected",
    "TTriggerOnDayStarted",
    "TTriggerOnHourChanged",
    "TTriggerOnCardSold",
    "TTriggerOnCardPurchased",
    "TTriggerOnCardUpgraded",
    "TTriggerOnCardSelected",
    "TTriggerOnShopVisited",
    "TTriggerOnLevelUp",
    "TTriggerOnCombatEnded",
}

_NON_COMBAT_ATTRIBUTES = {"SellPrice", "BuyPrice", "Income", "Gold"}


def _is_non_combat_trigger(trigger: dict[str, Any]) -> bool:
    """True als de trigger (ook binnen een TTriggerOr) nooit in een gevecht afgaat."""
    ttype = trigger.get("$type", "")
    if ttype in _NON_COMBAT_TRIGGERS:
        return True
    subs = trigger.get("Triggers")
    if ttype == "TTriggerOr" and isinstance(subs, list) and subs:
        return all(isinstance(t, dict) and _is_non_combat_trigger(t) for t in subs)
    return False

_PRODUCER_BY_ACTION = {
    "TActionPlayerDamage": "Damage",
    "TActionPlayerBurnApply": "Burn",
    "TActionPlayerPoisonApply": "Poison",
    "TActionPlayerShieldApply": "Shield",
    "TActionPlayerHeal": "Heal",
    "TActionPlayerRegenApply": "Regen",
    "TActionPlayerRageApply": "Rage",
    "TActionCardHaste": "Haste",
    "TActionCardSlow": "Slow",
    "TActionCardFreeze": "Freeze",
    "TActionCardCharge": "Charge",
    "TActionCardReload": "Ammo",
    "TActionCardFlyingStart": "Flying",
}

_ENCOUNTER_TAG_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (tag, re.compile(rf"\b(?:{pat})\b", re.IGNORECASE))
    for tag, pat in [
        ("Weapon", r"weapons?"),
        ("Property", r"propert(?:y|ies)"),
        ("Tool", r"tools?"),
        ("Friend", r"friends?"),
        ("Potion", r"potions?"),
        ("Aquatic", r"aquatic"),
        ("Tech", r"tech"),
        ("Shield", r"shields?|defensive"),
        ("Heal", r"heal(?:ing)?"),
        ("Regen", r"regen(?:eration)?"),
        ("Burn", r"burn"),
        ("Poison", r"poison"),
        ("Freeze", r"freeze|icy"),
        ("Haste", r"haste"),
        ("Slow", r"slow"),
        ("Ammo", r"ammo"),
        ("Crit", r"crit(?:ical)?"),
        ("Vehicle", r"vehicles?"),
        ("Food", r"food"),
        ("Relic", r"relics?"),
        ("Toy", r"toys?"),
        ("Apparel", r"apparel"),
        ("Dragon", r"dragons?"),
        ("Flying", r"flying"),
        ("Economy", r"economy"),
        ("Value", r"value"),
        ("Gold", r"gold"),
        ("Income", r"income"),
        ("Max Health", r"max health|health"),
        ("XP", r"xp|experience"),
        ("Loot", r"loot"),
    ]
]
_ENCOUNTER_SIZE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (sz, re.compile(rf"\b{sz}\b", re.IGNORECASE)) for sz in ("Small", "Medium", "Large")
]


def _strip_rich_text(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()


def _resolve_placeholder_value(
    raw_entry: dict[str, Any],
    ref_kind: str,
    ref_id: str,
    attrs: dict[str, Any],
    suffix: str = "",
) -> str | None:
    section = raw_entry.get("Abilities" if ref_kind == "ability" else "Auras") or {}
    obj = section.get(ref_id)
    if not isinstance(obj, dict):
        return None
    action = obj.get("Action") or {}
    val = action.get("Value")
    if isinstance(val, dict):
        vtype = val.get("$type", "")
        if suffix == "mod" and vtype == "TReferenceValueCardCount":
            # "{aura.N.mod}": the multiplier applied per counted card (e.g. Great Eagle: 4 Rage per Flying item)
            mv = (val.get("Modifier") or {}).get("Value") or {}
            if mv.get("$type") == "TFixedValue" and mv.get("Value") is not None:
                num = mv["Value"]
                return str(int(num)) if float(num).is_integer() else str(num)
        if vtype == "TFixedValue" and val.get("Value") is not None:
            num = val["Value"]
            return str(int(num)) if float(num).is_integer() else str(num)
        if vtype == "TReferenceValueCardAttribute":
            attr_name = val.get("AttributeType")
            if attr_name and attr_name in attrs:
                num = attrs[attr_name]
                if isinstance(num, (int, float)):
                    return str(int(num)) if float(num).is_integer() else str(num)
    if "ReferenceValue" in action and isinstance(action["ReferenceValue"], dict):
        rv = action["ReferenceValue"]
        if rv.get("$type") == "TReferenceValueCardAttribute":
            attr_name = rv.get("AttributeType")
            if attr_name and attr_name in attrs:
                return str(attrs[attr_name])
    attr_map = {
        "TActionPlayerDamage": "DamageAmount",
        "TActionPlayerBurnApply": "BurnApplyAmount",
        "TActionPlayerPoisonApply": "PoisonApplyAmount",
        "TActionPlayerShieldApply": "ShieldApplyAmount",
        "TActionPlayerHeal": "HealAmount",
        "TActionPlayerRegenApply": "RegenApplyAmount",
        "TActionCardHaste": "HasteAmount",
        "TActionCardSlow": "SlowAmount",
        "TActionCardFreeze": "FreezeAmount",
        "TActionCardCharge": "ChargeAmount",
    }
    a_key = attr_map.get(action.get("$type", ""))
    if a_key and a_key in attrs:
        v = attrs[a_key]
        if a_key.endswith("Amount") and isinstance(v, (int, float)) and "Cooldown" not in a_key:
            if action.get("$type") in {"TActionCardHaste", "TActionCardSlow", "TActionCardFreeze", "TActionCardCharge"}:
                sec = v / 1000.0
                return f"{sec:g}s"
        return str(v)
    return None


def _compute_polarity(action_type: str, attribute: str | None, operation: str | None) -> int:
    if action_type in _HARMFUL_ACTIONS:
        return -1
    if action_type in _HELPFUL_ACTIONS:
        return 1
    if action_type in ("TAuraActionCardModifyAttribute", "TActionCardModifyAttribute"):
        if attribute == "CooldownMax":
            return 1 if operation == "Subtract" else -1
        if operation == "Subtract":
            return -1
        return 1
    return 1


def _extract_conditions_tags(cond: dict[str, Any] | None, out: set[str]) -> None:
    if not isinstance(cond, dict):
        return
    ctype = cond.get("$type", "")
    if ctype in ("TCardConditionalAnd", "TCardConditionalOr"):
        for sub in cond.get("Conditions") or []:
            _extract_conditions_tags(sub, out)
    elif ctype == "TCardConditionalNot":
        _extract_conditions_tags(cond.get("Condition"), out)
    elif ctype == "TCardConditionalTag":
        for t in cond.get("Tags") or []:
            out.add(t)
    elif ctype == "TCardConditionalHiddenTag":
        for t in cond.get("Tags") or []:
            out.add(t)


@dataclass
class PositionalRule:
    role: str  # "action" | "trigger"
    target_mode: str  # Neighbor, LeftCard, RightCard, AllLeftCards, AllRightCards, LeftMostCard, RightMostCard
    include_origin: bool
    action_type: str
    attribute: str | None
    operation: str | None
    polarity: int
    condition: dict[str, Any] | None
    description: str
    is_combat: bool = True
    trigger_type: str = ""


@dataclass
class StructSection:
    """Gestructureerde ``Abilities``/``Auras`` van een kaart of enchantment (ruwe speldata, voor de gevechtssimulator)."""

    abilities: dict[str, dict[str, Any]] = field(default_factory=dict)
    auras: dict[str, dict[str, Any]] = field(default_factory=dict)
    # tier -> (ability-ids, aura-ids) die in die tier actief zijn
    tier_ids: dict[str, tuple[list[str], list[str]]] = field(default_factory=dict)
    # eigen attributen per tier (enchantments hebben per tier eigen waarden); leeg voor de basiskaart
    tier_attrs: dict[str, dict[str, Any]] = field(default_factory=dict)
    source: str = ""  # "" = basiskaart, anders enchantment-naam


def _make_struct_section(raw: dict[str, Any], source: str = "") -> StructSection:
    abilities = {str(k): v for k, v in (raw.get("Abilities") or {}).items() if isinstance(v, dict)}
    auras = {str(k): v for k, v in (raw.get("Auras") or {}).items() if isinstance(v, dict)}
    tier_ids: dict[str, tuple[list[str], list[str]]] = {}
    tier_attrs: dict[str, dict[str, Any]] = {}
    for tier, tdata in (raw.get("Tiers") or {}).items():
        if not isinstance(tdata, dict):
            continue
        tier_ids[tier] = (
            [str(i) for i in tdata.get("AbilityIds") or []],
            [str(i) for i in tdata.get("AuraIds") or []],
        )
        if source:
            tier_attrs[tier] = dict(tdata.get("Attributes") or {})
    return StructSection(abilities, auras, tier_ids, tier_attrs, source)


@dataclass
class EnchantmentSpec:
    name: str
    tags: list[str] = field(default_factory=list)
    hidden_tags: list[str] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)
    tooltips: list[str] = field(default_factory=list)
    positional_rules: list[PositionalRule] = field(default_factory=list)
    produces: set[str] = field(default_factory=set)
    references: set[str] = field(default_factory=set)
    adds_combat: bool = False
    adds_multicast: int = 0
    doubles_effect: bool = False
    structure: StructSection | None = None


@dataclass
class CardItem:
    id: str
    title: str
    internal_name: str
    size: str
    slots: int
    starting_tier: str
    heroes: list[str]
    tags: list[str]
    hidden_tags: list[str]
    cooldown_ms: int
    tier_attributes: dict[str, dict[str, Any]]
    tooltips: list[str]
    positional_rules: list[PositionalRule] = field(default_factory=list)
    produces: set[str] = field(default_factory=set)
    references: set[str] = field(default_factory=set)
    is_playable: bool = True
    art_key: str = ""
    is_combat_item: bool = True
    has_self_charge_trigger: bool = False
    has_scaling: bool = False
    enchantments: dict[str, EnchantmentSpec] = field(default_factory=dict)
    active_enchantment: str = ""
    wants_heated: bool = False
    wants_chilled: bool = False
    structure: list[StructSection] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "size": self.size,
            "slots": self.slots,
            "starting_tier": self.starting_tier,
            "heroes": self.heroes,
            "tags": self.tags,
            "hidden_tags": self.hidden_tags,
            "cooldown_ms": self.cooldown_ms,
            "tooltips": self.tooltips,
            "art_key": self.art_key,
            "icon_url": f"/api/icons/{self.id}",
            "is_combat_item": self.is_combat_item,
        }


@dataclass
class SkillSectionRule:
    role: str  # "action" | "trigger"
    action_type: str
    attribute: str | None
    polarity: int
    condition: dict[str, Any] | None
    description: str
    is_combat: bool = True


@dataclass
class SkillCard:
    id: str
    title: str
    heroes: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    hidden_tags: list[str] = field(default_factory=list)
    starting_tier: str = "Bronze"
    tooltips: list[str] = field(default_factory=list)
    tier_attributes: dict[str, dict[str, Any]] = field(default_factory=dict)
    positional_rules: list[PositionalRule] = field(default_factory=list)
    section_rules: list[SkillSectionRule] = field(default_factory=list)
    is_playable: bool = True
    art_key: str = ""
    structure: list[StructSection] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "heroes": self.heroes,
            "tags": self.tags,
            "starting_tier": self.starting_tier,
            "tooltips": self.tooltips,
            "art_key": self.art_key,
            "icon_url": f"/api/skill-icons/{self.id}",
        }


@dataclass
class SimpleCard:
    id: str
    card_type: str
    title: str
    heroes: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    tooltips: list[str] = field(default_factory=list)
    description: str = ""
    art_key: str = ""
    internal_name: str = ""
    is_shop: bool = False
    is_skill_vendor: bool = False
    is_upgrade_or_enchant: bool = False
    focus_tags: list[str] = field(default_factory=list)
    focus_sizes: list[str] = field(default_factory=list)

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "card_type": self.card_type,
            "title": self.title,
            "heroes": self.heroes,
            "tags": self.tags,
            "tooltips": self.tooltips,
            "description": self.description,
            "is_shop": self.is_shop,
            "is_skill_vendor": self.is_skill_vendor,
            "is_upgrade_or_enchant": self.is_upgrade_or_enchant,
            "focus_tags": self.focus_tags,
            "focus_sizes": self.focus_sizes,
        }


@dataclass
class MonsterItemSpec:
    template_id: str
    title: str = ""
    tier: str = "Bronze"
    enchantment: str = ""
    socket: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class MonsterSkillSpec:
    template_id: str
    title: str = ""
    tier: str = "Bronze"


@dataclass
class MonsterSpec:
    encounter_id: str
    monster_template_id: str
    title: str
    health_max: int
    level: int = 0
    regen: int = 0
    items: list[MonsterItemSpec] = field(default_factory=list)
    skills: list[MonsterSkillSpec] = field(default_factory=list)
    slot_effects: dict[int, str] = field(default_factory=dict)
    reward_gold: int = 0
    reward_xp: int = 0
    sandstorm_enabled: bool = True
    starting_tier: str = "Bronze"
    spawning_eligibility: str = ""


def _parse_socket_index(socket_id: str | None) -> int:
    if not socket_id:
        return 0
    m = re.search(r"(\d+)$", str(socket_id))
    return int(m.group(1)) if m else 0


def _resolve_socket_effect_name(internal_name: str | None) -> str:
    if not internal_name:
        return ""
    m = re.match(r"^\[([^\]]+)\]", str(internal_name).strip())
    token = m.group(1).strip() if m else str(internal_name).strip()
    note_m = re.match(r"^([A-G])\s+Note$", token, re.IGNORECASE)
    if note_m:
        return f"Note_{note_m.group(1).upper()}"
    return normalize_slot_effect(token)


class GameData:
    """In-memory index of all cards from The Bazaar GameData.db."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.items_by_id: dict[str, CardItem] = {}
        self.skills_by_id: dict[str, SkillCard] = {}
        self.encounters_by_id: dict[str, SimpleCard] = {}
        self.monsters_by_encounter_id: dict[str, MonsterSpec] = {}
        self.items_by_title_lower: dict[str, CardItem] = {}
        self.skills_by_title_lower: dict[str, SkillCard] = {}
        self.encounters_by_title_lower: dict[str, SimpleCard] = {}
        self.monsters_by_title_lower: dict[str, MonsterSpec] = {}
        self.playable_items: list[CardItem] = []
        self.playable_skills: list[SkillCard] = []
        self.playable_encounters: list[SimpleCard] = []
        self._effective_cache: dict[tuple[str, str], CardItem] = {}
        self.all_titles_for_ocr: list[str] = []
        # Shop-tierkansen per dag uit ``game_modes`` (HOME-210): niet hardcoden.
        self.shop_tier_odds_by_day: dict[int, dict[str, float]] = {}
        self.loaded = False
        if db_path.exists():
            self._load()

    def _load(self) -> None:
        uri = f"file:{self.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        raw_combat_encounters: list[tuple[str, str, dict[str, Any]]] = []
        raw_monsters_by_id: dict[str, dict[str, Any]] = {}
        socket_effect_by_id: dict[str, str] = {}
        try:
            cur = conn.cursor()
            for cid, blob in cur.execute("SELECT Id, Data FROM cards"):
                raw = json.loads(blob.decode("utf-8"))
                ctype = raw.get("$type", "")
                title = (
                    (raw.get("Localization") or {}).get("Title", {}).get("Text")
                    or raw.get("InternalName")
                    or cid
                ).strip()
                if ctype == "TCardItem":
                    item = self._parse_item(cid, title, raw)
                    self.items_by_id[cid] = item
                elif ctype == "TCardSkill":
                    self.skills_by_id[cid] = self._parse_skill(cid, title, raw)
                elif ctype.startswith("TCardEncounter"):
                    self.encounters_by_id[cid] = self._parse_encounter(cid, ctype, title, raw)
                    if ctype == "TCardEncounterCombat":
                        raw_combat_encounters.append((cid, title, raw))
                elif ctype in ("TCardSocketEffect", "TCardMusicNoteSocketEffect"):
                    eff_name = _resolve_socket_effect_name(raw.get("InternalName") or title)
                    if eff_name:
                        socket_effect_by_id[cid] = eff_name

            has_monsters = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='monsters'"
            ).fetchone()
            if has_monsters:
                for mid, blob in cur.execute("SELECT Id, Data FROM monsters"):
                    raw_monsters_by_id[mid] = json.loads(blob.decode("utf-8"))

            has_modes = cur.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='game_modes'"
            ).fetchone()
            if has_modes:
                row = cur.execute("SELECT Data FROM game_modes LIMIT 1").fetchone()
                if row:
                    try:
                        mode_raw = json.loads(
                            row[0].decode("utf-8") if isinstance(row[0], (bytes, bytearray)) else row[0]
                        )
                        table = (
                            mode_raw.get("ItemSkillSpawnTierPercantagesByDay")
                            or mode_raw.get("ItemSkillSpawnTierPercentagesByDay")
                            or {}
                        )
                        for day_key, odds in table.items():
                            try:
                                day_int = int(day_key)
                            except (TypeError, ValueError):
                                continue
                            if isinstance(odds, dict):
                                self.shop_tier_odds_by_day[day_int] = {
                                    str(k): float(v)
                                    for k, v in odds.items()
                                    if isinstance(v, (int, float))
                                }
                    except (ValueError, TypeError):
                        self.shop_tier_odds_by_day = {}
        finally:
            conn.close()

        for cid, title, raw_enc in raw_combat_encounters:
            spec = self._parse_monster(cid, title, raw_enc, raw_monsters_by_id, socket_effect_by_id)
            if spec is not None:
                self.monsters_by_encounter_id[cid] = spec

        elig_rank = {"Always": 3, "GuidOnly": 2, "Never": 1}
        for spec in self.monsters_by_encounter_id.values():
            key = spec.title.strip().lower()
            if not key or key.startswith("[") or key == spec.encounter_id:
                continue
            existing = self.monsters_by_title_lower.get(key)
            score_new = (
                elig_rank.get(spec.spawning_eligibility, 0),
                1 if spec.items else 0,
                spec.level,
            )
            score_old = (
                (
                    elig_rank.get(existing.spawning_eligibility, 0),
                    1 if existing.items else 0,
                    existing.level,
                )
                if existing
                else (-1, -1, -1)
            )
            if existing is None or score_new > score_old:
                self.monsters_by_title_lower[key] = spec

        # Index playable items cleanly; avoid spawner/dummy duplicates overwriting real items
        for item in self.items_by_id.values():
            key = item.title.lower()
            existing = self.items_by_title_lower.get(key)
            if existing is None or (item.is_playable and not existing.is_playable):
                self.items_by_title_lower[key] = item

        for sk in self.skills_by_id.values():
            key = sk.title.lower()
            existing = self.skills_by_title_lower.get(key)
            if existing is None or (sk.is_playable and not existing.is_playable):
                self.skills_by_title_lower[key] = sk
            if sk.is_playable and not sk.title.startswith("[DEBUG]"):
                self.playable_skills.append(sk)
        self.playable_skills.sort(key=lambda s: s.title)

        type_rank = {
            "TCardEncounterEvent": 4,
            "TCardEncounterPedestal": 3,
            "TCardEncounterStep": 2,
            "TCardEncounterCombat": 1,
        }
        for enc in self.encounters_by_id.values():
            t = enc.title.strip()
            if not t or t.startswith("[") or t == enc.id:
                continue
            key = t.lower()
            existing = self.encounters_by_title_lower.get(key)
            score_new = (10 if enc.description else 0) + type_rank.get(enc.card_type, 0)
            score_old = (
                ((10 if existing.description else 0) + type_rank.get(existing.card_type, 0))
                if existing
                else -1
            )
            if existing is None or score_new > score_old:
                self.encounters_by_title_lower[key] = enc

        self.playable_encounters = sorted(
            self.encounters_by_title_lower.values(), key=lambda e: e.title
        )

        seen_titles: set[str] = set()
        for item in self.items_by_id.values():
            if item.is_playable:
                self.playable_items.append(item)
                if item.title not in seen_titles:
                    seen_titles.add(item.title)
                    self.all_titles_for_ocr.append(item.title)
        self.playable_items.sort(key=lambda c: c.title)
        self.loaded = True

    def _resolve_tooltips(self, raw: dict[str, Any], base_attrs: dict[str, Any]) -> list[str]:
        out: list[str] = []
        for tt in (raw.get("Localization") or {}).get("Tooltips") or []:
            txt = ((tt.get("Content") or {}).get("Text") or "").strip()
            if not txt:
                continue

            def _repl(m: re.Match[str]) -> str:
                resolved = _resolve_placeholder_value(raw, m.group(1), m.group(2), base_attrs, m.group(3) or "")
                return resolved if resolved is not None else m.group(0)

            txt = re.sub(r"\{(ability|aura)\.([^.}]+)(?:\.([^}]+))?\}", _repl, txt)
            out.append(_strip_rich_text(txt))
        return out

    def _parse_skill(self, cid: str, title: str, raw: dict[str, Any]) -> SkillCard:
        starting_tier = raw.get("StartingTier") or "Bronze"
        tiers_raw = raw.get("Tiers") or {}
        merged_tiers: dict[str, dict[str, Any]] = {}
        running_attrs: dict[str, Any] = {}
        for tier in TIER_ORDER:
            if tier in tiers_raw:
                t_attrs = (tiers_raw[tier] or {}).get("Attributes") or {}
                running_attrs = {**running_attrs, **t_attrs}
                merged_tiers[tier] = dict(running_attrs)
        starting_attrs = merged_tiers.get(starting_tier) or (
            next(iter(merged_tiers.values()), {})
        )
        tooltips = self._resolve_tooltips(raw, starting_attrs)

        pos_rules: list[PositionalRule] = []
        sec_rules: list[SkillSectionRule] = []

        for section_name in ("Abilities", "Auras"):
            section = raw.get(section_name) or {}
            for _, entry in section.items():
                if not isinstance(entry, dict):
                    continue
                action = entry.get("Action") or {}
                action_type = action.get("$type", "")
                attr = action.get("AttributeType")
                op = action.get("Operation")
                trigger = entry.get("Trigger") or {}
                trigger_type = trigger.get("$type", "")

                entry_is_combat = (
                    not _is_non_combat_trigger(trigger)
                    and attr not in _NON_COMBAT_ATTRIBUTES
                )
                desc = (
                    entry.get("InternalDescription")
                    or entry.get("InternalName")
                    or (tooltips[0] if tooltips else title)
                )
                pol = _compute_polarity(action_type, attr, op)

                target = action.get("Target") or {}
                ttype = target.get("$type", "")
                if ttype in ("TTargetCardXMost", "TTargetCardPositional"):
                    pos_rules.append(
                        PositionalRule(
                            role="action",
                            target_mode=target.get("TargetMode") or "LeftMostCard",
                            include_origin=bool(target.get("IncludeOrigin", False)),
                            action_type=action_type,
                            attribute=attr,
                            operation=op,
                            polarity=pol,
                            condition=target.get("Conditions"),
                            description=desc,
                            is_combat=entry_is_combat,
                            trigger_type=trigger_type,
                        )
                    )
                elif ttype == "TTargetCardSection":
                    sec_rules.append(
                        SkillSectionRule(
                            role="action",
                            action_type=action_type,
                            attribute=attr,
                            polarity=pol,
                            condition=target.get("Conditions"),
                            description=desc,
                            is_combat=entry_is_combat,
                        )
                    )

                subj = trigger.get("Subject") or {}
                stype = subj.get("$type", "")
                if stype in ("TTargetCardXMost", "TTargetCardPositional"):
                    pos_rules.append(
                        PositionalRule(
                            role="trigger",
                            target_mode=subj.get("TargetMode") or "LeftMostCard",
                            include_origin=bool(subj.get("IncludeOrigin", False)),
                            action_type=action_type,
                            attribute=attr,
                            operation=op,
                            polarity=1,
                            condition=subj.get("Conditions"),
                            description=desc,
                            is_combat=entry_is_combat,
                            trigger_type=trigger_type,
                        )
                    )
                elif stype == "TTargetCardSection":
                    sec_rules.append(
                        SkillSectionRule(
                            role="trigger",
                            action_type=action_type,
                            attribute=attr,
                            polarity=1,
                            condition=subj.get("Conditions"),
                            description=desc,
                            is_combat=entry_is_combat,
                        )
                    )

        is_playable = bool(tiers_raw) or bool(tooltips)
        return SkillCard(
            id=cid,
            title=title,
            heroes=list(raw.get("Heroes") or []),
            tags=list(raw.get("Tags") or []),
            hidden_tags=list(raw.get("HiddenTags") or []),
            starting_tier=starting_tier,
            tooltips=tooltips,
            tier_attributes=merged_tiers,
            positional_rules=pos_rules,
            section_rules=sec_rules,
            is_playable=is_playable,
            art_key=str(raw.get("ArtKey") or "").strip(),
            structure=[_make_struct_section(raw)],
        )

    def _parse_encounter(
        self, cid: str, ctype: str, title: str, raw: dict[str, Any]
    ) -> SimpleCard:
        loc = raw.get("Localization") or {}
        raw_desc = ((loc.get("Description") or {}).get("Text") or "").strip()
        if raw_desc:
            def _repl_desc(m: re.Match[str]) -> str:
                resolved = _resolve_placeholder_value(raw, m.group(1), m.group(2), {})
                return resolved if resolved is not None else m.group(0)

            raw_desc = re.sub(r"\{(ability|aura)\.([^.}]+)(?:\.[^}]+)?\}", _repl_desc, raw_desc)
            raw_desc = re.sub(r"\s*\[\{(?:ability|aura)\.[^}]+\}\]", "", raw_desc)
        description = _strip_rich_text(raw_desc)
        tooltips = self._resolve_tooltips(raw, {})
        text_l = f"{title} {description} {' '.join(tooltips)}".lower()

        is_skill_vendor = ("teaches" in text_l or bool(re.search(r"\bskills?\b", text_l))) and not (
            "kill" in text_l and not re.search(r"\bskills?\b", text_l)
        )
        is_shop = ("sells " in text_l) or (
            ctype == "TCardEncounterEvent"
            and any(w in text_l for w in ("merchant", "shop", "vendor"))
        )
        is_upgrade_or_enchant = (ctype == "TCardEncounterPedestal") or any(
            w in text_l for w in ("upgrade", "enchant", "transform")
        )
        focus_sizes = [
            sz for sz, pat in _ENCOUNTER_SIZE_PATTERNS if pat.search(f"{title} {description}")
        ]
        focus_tags = [tag for tag, pat in _ENCOUNTER_TAG_PATTERNS if pat.search(text_l)]

        return SimpleCard(
            id=cid,
            card_type=ctype,
            title=title,
            heroes=list(raw.get("Heroes") or []),
            tags=list(raw.get("Tags") or []),
            tooltips=tooltips,
            description=description,
            art_key=str(raw.get("ArtKey") or "").strip(),
            internal_name=str(raw.get("InternalName") or title),
            is_shop=is_shop,
            is_skill_vendor=is_skill_vendor,
            is_upgrade_or_enchant=is_upgrade_or_enchant,
            focus_tags=focus_tags,
            focus_sizes=focus_sizes,
        )

    def _parse_item(self, cid: str, title: str, raw: dict[str, Any]) -> CardItem:
        size = raw.get("Size") or "Small"
        slots = SIZE_TO_SLOTS.get(size, 1)
        starting_tier = raw.get("StartingTier") or "Bronze"
        tiers_raw = raw.get("Tiers") or {}

        merged_tiers: dict[str, dict[str, Any]] = {}
        running_attrs: dict[str, Any] = {}
        for tier in TIER_ORDER:
            if tier in tiers_raw:
                t_attrs = (tiers_raw[tier] or {}).get("Attributes") or {}
                running_attrs = {**running_attrs, **t_attrs}
                merged_tiers[tier] = dict(running_attrs)

        base_attrs = merged_tiers.get(starting_tier) or (
            next(iter(merged_tiers.values()), {})
        )
        cooldown_ms = int(base_attrs.get("CooldownMax") or 0)

        tooltips = self._resolve_tooltips(raw, base_attrs)

        rules: list[PositionalRule] = []
        produces: set[str] = set()
        references: set[str] = set()

        hidden_tags = list(raw.get("HiddenTags") or [])
        tags = list(raw.get("Tags") or [])

        rules, produces, references, has_combat_effect, has_self_charge_trigger, has_scaling, _ = (
            self._extract_section_effects(raw, title, tooltips, base_combat=cooldown_ms > 0)
        )
        for ht in hidden_tags:
            if ht.endswith("Reference"):
                references.add(ht[: -len("Reference")])
            else:
                produces.add(ht)

        enchantments: dict[str, EnchantmentSpec] = {}
        for raw_ename, edata in (raw.get("Enchantments") or {}).items():
            ename = normalize_enchantment(raw_ename)
            if not ename or not isinstance(edata, dict):
                continue
            e_attrs = dict(edata.get("Attributes") or {})
            e_tooltips = self._resolve_tooltips(edata, e_attrs)
            e_rules, e_prod, e_ref, e_combat, _, _, adds_mc = self._extract_section_effects(
                edata, f"{ename} {title}", e_tooltips, base_combat=False
            )
            e_tags = list(edata.get("Tags") or [])
            e_htags = list(edata.get("HiddenTags") or [])
            for ht in e_htags:
                if ht.endswith("Reference"):
                    e_ref.add(ht[: -len("Reference")])
                else:
                    e_prod.add(ht)
            ett_l = " ".join(e_tooltips).lower()
            if "multicast" in ett_l and adds_mc == 0:
                adds_mc = 1
            doubles = any(
                p in ett_l
                for p in (
                    "double damage",
                    "double burn",
                    "double poison",
                    "double shield",
                    "double heal",
                    "double regen",
                )
            )
            enchantments[ename] = EnchantmentSpec(
                name=ename,
                tags=e_tags,
                hidden_tags=e_htags,
                attributes=e_attrs,
                tooltips=e_tooltips,
                positional_rules=e_rules,
                produces=e_prod,
                references=e_ref,
                adds_combat=e_combat,
                adds_multicast=adds_mc,
                doubles_effect=doubles,
                structure=_make_struct_section(edata, ename),
            )

        tt_l = " ".join(tooltips).lower()
        wants_heated = "heated:" in tt_l
        wants_chilled = "chilled:" in tt_l
        for sec_name in ("Abilities", "Auras"):
            sec = raw.get(sec_name) or {}
            if not isinstance(sec, dict):
                continue
            for entry in sec.values():
                if not isinstance(entry, dict):
                    continue
                for pr in entry.get("Prerequisites") or []:
                    if not isinstance(pr, dict):
                        continue
                    cond = (pr.get("Subject") or {}).get("Conditions") or {}
                    if cond.get("$type") == "TCardConditionalAttribute":
                        attr = cond.get("Attribute")
                        if attr == "Heated":
                            wants_heated = True
                        elif attr == "Chilled":
                            wants_chilled = True

        is_playable = bool(tiers_raw) or bool(tooltips)
        return CardItem(
            id=cid,
            title=title,
            internal_name=raw.get("InternalName") or title,
            size=size,
            slots=slots,
            starting_tier=starting_tier,
            heroes=list(raw.get("Heroes") or []),
            tags=tags,
            hidden_tags=hidden_tags,
            cooldown_ms=cooldown_ms,
            tier_attributes=merged_tiers,
            tooltips=tooltips,
            positional_rules=rules,
            produces=produces,
            references=references,
            is_playable=is_playable,
            art_key=str(raw.get("ArtKey") or ""),
            is_combat_item=has_combat_effect,
            has_self_charge_trigger=has_self_charge_trigger,
            has_scaling=has_scaling,
            enchantments=enchantments,
            wants_heated=wants_heated,
            wants_chilled=wants_chilled,
            structure=[_make_struct_section(raw)],
        )

    def _extract_section_effects(
        self,
        raw_obj: dict[str, Any],
        title: str,
        tooltips: list[str],
        *,
        base_combat: bool = False,
    ) -> tuple[list[PositionalRule], set[str], set[str], bool, bool, bool, int]:
        rules: list[PositionalRule] = []
        produces: set[str] = set()
        references: set[str] = set()
        has_combat_effect = base_combat
        has_self_charge_trigger = False
        has_scaling = False
        adds_multicast = 0

        for section_name in ("Abilities", "Auras"):
            section = raw_obj.get(section_name) or {}
            for _, entry in section.items():
                if not isinstance(entry, dict):
                    continue
                action = entry.get("Action") or {}
                action_type = action.get("$type", "")
                attr = action.get("AttributeType")
                trigger = entry.get("Trigger") or {}
                trigger_type = trigger.get("$type", "")

                entry_is_combat = True
                if _is_non_combat_trigger(trigger):
                    entry_is_combat = False
                elif attr in _NON_COMBAT_ATTRIBUTES:
                    entry_is_combat = False

                if entry_is_combat:
                    if section_name == "Abilities" and trigger_type:
                        has_combat_effect = True
                    elif section_name == "Auras" and action_type == "TAuraActionCardModifyAttribute" and attr not in _NON_COMBAT_ATTRIBUTES:
                        has_combat_effect = True

                target = action.get("Target") or {}
                ttype = target.get("$type", "")
                if (
                    entry_is_combat
                    and trigger_type == "TTriggerOnItemUsed"
                    and action_type == "TActionCardCharge"
                    and ttype == "TTargetCardSelf"
                ):
                    has_self_charge_trigger = True

                if (
                    entry_is_combat
                    and action_type in ("TActionCardModifyAttribute", "TAuraActionCardModifyAttribute")
                    and ttype == "TTargetCardSelf"
                    and attr in ("DamageAmount", "BurnApplyAmount", "PoisonApplyAmount", "ShieldApplyAmount", "Multicast", "CritChance")
                ):
                    has_scaling = True
                    if attr == "Multicast":
                        adds_multicast = 1

                if action_type in _PRODUCER_BY_ACTION:
                    produces.add(_PRODUCER_BY_ACTION[action_type])

                desc = (
                    entry.get("InternalDescription")
                    or entry.get("InternalName")
                    or (tooltips[0] if tooltips else title)
                )

                if ttype in ("TTargetCardPositional", "TTargetCardXMost"):
                    tmode = target.get("TargetMode") or "Neighbor"
                    op = action.get("Operation")
                    rules.append(
                        PositionalRule(
                            role="action",
                            target_mode=tmode,
                            include_origin=bool(target.get("IncludeOrigin", False)),
                            action_type=action_type,
                            attribute=attr,
                            operation=op,
                            polarity=_compute_polarity(action_type, attr, op),
                            condition=target.get("Conditions"),
                            description=desc,
                            is_combat=entry_is_combat,
                            trigger_type=trigger_type,
                        )
                    )
                elif ttype == "TTargetCardSection":
                    _extract_conditions_tags(target.get("Conditions"), references)

                subj = trigger.get("Subject") or {}
                stype = subj.get("$type", "")
                if stype in ("TTargetCardPositional", "TTargetCardXMost"):
                    tmode = subj.get("TargetMode") or "Neighbor"
                    rules.append(
                        PositionalRule(
                            role="trigger",
                            target_mode=tmode,
                            include_origin=bool(subj.get("IncludeOrigin", False)),
                            action_type=action_type,
                            attribute=attr,
                            operation=action.get("Operation"),
                            polarity=1,
                            condition=subj.get("Conditions"),
                            description=desc,
                            is_combat=entry_is_combat,
                            trigger_type=trigger_type,
                        )
                    )
                elif stype == "TTargetCardSection":
                    _extract_conditions_tags(subj.get("Conditions"), references)

        tt_joined = " ".join(tooltips).lower()
        if any(p in tt_joined for p in ("double this item", "equal to", "for each", "+100% crit")):
            has_scaling = True

        return rules, produces, references, has_combat_effect, has_self_charge_trigger, has_scaling, adds_multicast

    def _search_cards(
        self, cards: list[Any], query: str, hero: str | None = None, limit: int = 15
    ) -> list[dict[str, Any]]:
        q = query.strip().lower()
        scored: list[tuple[int, Any]] = []
        for card in cards:
            title_l = card.title.lower()
            if q and q not in title_l:
                continue
            score = 0
            if q:
                if title_l == q:
                    score += 100
                elif title_l.startswith(q):
                    score += 60
                else:
                    score += 30
            if hero and hero in card.heroes:
                score += 20
            elif "Common" in card.heroes:
                score += 5
            scored.append((score, card))
        scored.sort(key=lambda x: (-x[0], x[1].title))
        return [c.to_summary() for _, c in scored[:limit]]

    def search_items(
        self, query: str, hero: str | None = None, limit: int = 15
    ) -> list[dict[str, Any]]:
        return self._search_cards(self.playable_items, query, hero=hero, limit=limit)

    def search_skills(
        self, query: str, hero: str | None = None, limit: int = 15
    ) -> list[dict[str, Any]]:
        return self._search_cards(self.playable_skills, query, hero=hero, limit=limit)

    def get_item(self, template_id: str) -> CardItem | None:
        return self.items_by_id.get(template_id)

    def get_effective_item(
        self, template_id: str, enchantment: str | None = None
    ) -> CardItem | None:
        card = self.items_by_id.get(template_id)
        ench = normalize_enchantment(enchantment)
        if not card or not ench:
            return card
        key = (card.id, ench)
        cached = self._effective_cache.get(key)
        if cached is not None:
            return cached

        spec = card.enchantments.get(ench)
        base_tiers = card.tier_attributes or {card.starting_tier: {}}
        merged_tiers: dict[str, dict[str, Any]] = {}
        ett_l = " ".join(spec.tooltips).lower() if spec else ""
        for tname, tdict in base_tiers.items():
            nd = dict(tdict)
            if spec:
                for ak, av in spec.attributes.items():
                    if isinstance(av, (int, float)) and av > 0:
                        nd[ak] = float(nd.get(ak) or 0) + float(av)
                if spec.adds_multicast > 0:
                    nd["Multicast"] = max(1, int(nd.get("Multicast") or 1)) + spec.adds_multicast
                if spec.doubles_effect:
                    for phrase, attr_k in (
                        ("double damage", "DamageAmount"),
                        ("double burn", "BurnApplyAmount"),
                        ("double poison", "PoisonApplyAmount"),
                        ("double shield", "ShieldApplyAmount"),
                        ("double heal", "HealAmount"),
                        ("double regen", "RegenApplyAmount"),
                    ):
                        if phrase in ett_l and attr_k in nd:
                            nd[attr_k] = float(nd[attr_k] or 0) * 2.0
            if ench == "Deadly":
                nd["CritChance"] = float(nd.get("CritChance") or 0) + 50.0
            merged_tiers[tname] = nd

        if spec is None:
            eff = CardItem(
                id=card.id,
                title=card.title,
                internal_name=card.internal_name,
                size=card.size,
                slots=card.slots,
                starting_tier=card.starting_tier,
                heroes=list(card.heroes),
                tags=list(card.tags),
                hidden_tags=list(card.hidden_tags),
                cooldown_ms=card.cooldown_ms,
                tier_attributes=merged_tiers,
                tooltips=list(card.tooltips),
                positional_rules=list(card.positional_rules),
                produces=set(card.produces),
                references=set(card.references),
                is_playable=card.is_playable,
                art_key=card.art_key,
                is_combat_item=card.is_combat_item,
                has_self_charge_trigger=card.has_self_charge_trigger,
                has_scaling=card.has_scaling,
                enchantments=card.enchantments,
                active_enchantment=ench,
                wants_heated=card.wants_heated,
                wants_chilled=card.wants_chilled,
                structure=list(card.structure),
            )
        else:
            eff = CardItem(
                id=card.id,
                title=card.title,
                internal_name=card.internal_name,
                size=card.size,
                slots=card.slots,
                starting_tier=card.starting_tier,
                heroes=list(card.heroes),
                tags=list(dict.fromkeys(card.tags + spec.tags)),
                hidden_tags=list(dict.fromkeys(card.hidden_tags + spec.hidden_tags)),
                cooldown_ms=card.cooldown_ms,
                tier_attributes=merged_tiers,
                tooltips=list(card.tooltips) + [f"[{ench}] {t}" for t in spec.tooltips],
                positional_rules=list(card.positional_rules) + list(spec.positional_rules),
                produces=set(card.produces) | set(spec.produces),
                references=set(card.references) | set(spec.references),
                is_playable=card.is_playable,
                art_key=card.art_key,
                is_combat_item=card.is_combat_item or spec.adds_combat or bool(spec.produces),
                has_self_charge_trigger=card.has_self_charge_trigger,
                has_scaling=card.has_scaling or spec.doubles_effect or spec.adds_multicast > 0,
                enchantments=card.enchantments,
                active_enchantment=ench,
                wants_heated=card.wants_heated,
                wants_chilled=card.wants_chilled,
                structure=list(card.structure) + ([spec.structure] if spec.structure else []),
            )

        self._effective_cache[key] = eff
        return eff

    def get_item_by_title(self, title: str) -> CardItem | None:
        return self.items_by_title_lower.get(title.strip().lower())

    def get_skill(self, template_id: str) -> SkillCard | None:
        return self.skills_by_id.get(template_id)

    def get_skill_by_title(self, title: str) -> SkillCard | None:
        return self.skills_by_title_lower.get(title.strip().lower())

    def _parse_monster(
        self,
        encounter_id: str,
        title: str,
        raw_enc: dict[str, Any],
        raw_monsters_by_id: dict[str, dict[str, Any]],
        socket_effect_by_id: dict[str, str],
    ) -> MonsterSpec | None:
        combatant = raw_enc.get("CombatantType") or {}
        monster_tid = str(combatant.get("MonsterTemplateId") or "").strip()
        if not monster_tid:
            return None
        raw_monster = raw_monsters_by_id.get(monster_tid)
        if not isinstance(raw_monster, dict):
            return None

        player = raw_monster.get("Player") or {}
        p_attrs = player.get("Attributes") or {}
        health_max = int(p_attrs.get("HealthMax") or 0)
        enc_level = int(combatant.get("Level") or 0)
        monster_level = int(p_attrs.get("Level") or 0)
        level = enc_level if enc_level > 0 else monster_level
        regen = int(p_attrs.get("HealthRegen") or 0)

        items: list[MonsterItemSpec] = []
        for raw_it in (player.get("Hand") or {}).get("Items") or []:
            if not isinstance(raw_it, dict):
                continue
            tid = str(raw_it.get("TemplateId") or "").strip()
            if not tid:
                continue
            card = self.items_by_id.get(tid)
            tier = str(raw_it.get("Tier") or (card.starting_tier if card else "Bronze"))
            ench = normalize_enchantment(raw_it.get("EnchantmentType"))
            socket = _parse_socket_index(raw_it.get("SocketId"))
            custom_attrs = dict(raw_it.get("Attributes") or {})
            items.append(
                MonsterItemSpec(
                    template_id=tid,
                    title=card.title if card else "",
                    tier=tier,
                    enchantment=ench,
                    socket=socket,
                    attributes=custom_attrs,
                )
            )
        items.sort(key=lambda x: x.socket)

        skills: list[MonsterSkillSpec] = []
        for raw_sk in player.get("Skills") or []:
            if not isinstance(raw_sk, dict):
                continue
            tid = str(raw_sk.get("TemplateId") or "").strip()
            if not tid:
                continue
            sk_card = self.skills_by_id.get(tid)
            tier = str(raw_sk.get("Tier") or (sk_card.starting_tier if sk_card else "Bronze"))
            skills.append(
                MonsterSkillSpec(
                    template_id=tid,
                    title=sk_card.title if sk_card else "",
                    tier=tier,
                )
            )

        slot_effects: dict[int, str] = {}
        for raw_se in (player.get("Socket") or {}).get("Effects") or []:
            if not isinstance(raw_se, dict):
                continue
            se_tid = str(raw_se.get("TemplateId") or "").strip()
            eff_name = socket_effect_by_id.get(se_tid, "")
            if eff_name:
                slot_effects[_parse_socket_index(raw_se.get("SocketId"))] = eff_name

        return MonsterSpec(
            encounter_id=encounter_id,
            monster_template_id=monster_tid,
            title=title,
            health_max=health_max,
            level=level,
            regen=regen,
            items=items,
            skills=skills,
            slot_effects=slot_effects,
            reward_gold=int(raw_enc.get("RewardCombatGold") or 0),
            reward_xp=int(raw_enc.get("RewardCombatXp") or 0),
            sandstorm_enabled=bool(raw_enc.get("SandstormEnabled", True)),
            starting_tier=str(raw_enc.get("StartingTier") or "Bronze"),
            spawning_eligibility=str(raw_enc.get("SpawningEligibility") or ""),
        )

    def shop_tier_odds(self, day: int) -> dict[str, float]:
        """Tierkansen in de shop voor ``day`` uit de speldata (leeg als de tabel ontbreekt)."""
        if not self.shop_tier_odds_by_day:
            return {}
        d = max(1, int(day or 1))
        if d in self.shop_tier_odds_by_day:
            return dict(self.shop_tier_odds_by_day[d])
        keys = sorted(self.shop_tier_odds_by_day)
        lower = [k for k in keys if k <= d]
        chosen = max(lower) if lower else keys[0]
        return dict(self.shop_tier_odds_by_day[chosen])

    def shop_tier_chance(self, day: int, tier: str) -> float | None:
        """Kans (0..1) dat de shop op ``day`` een item van ``tier`` aanbiedt."""
        odds = self.shop_tier_odds(day)
        if not odds:
            return None
        return float(odds.get(tier, 0.0))

    def get_encounter(self, template_id: str) -> SimpleCard | None:
        return self.encounters_by_id.get(template_id)

    def get_encounter_by_title(self, title: str) -> SimpleCard | None:
        return self.encounters_by_title_lower.get(title.strip().lower())

    def get_monster(self, encounter_id: str) -> MonsterSpec | None:
        return self.monsters_by_encounter_id.get(encounter_id)

    def get_monster_by_title(self, title: str) -> MonsterSpec | None:
        return self.monsters_by_title_lower.get(title.strip().lower())

    def search_encounters(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        q = query.strip().lower()
        scored: list[tuple[int, SimpleCard]] = []
        for enc in self.playable_encounters:
            title_l = enc.title.lower()
            desc_l = enc.description.lower()
            if q and q not in title_l and q not in desc_l:
                continue
            score = 0
            if q:
                if title_l == q:
                    score += 100
                elif title_l.startswith(q):
                    score += 60
                elif q in title_l:
                    score += 35
                else:
                    score += 15
            if enc.is_shop or enc.is_skill_vendor or enc.is_upgrade_or_enchant:
                score += 15
            if enc.description:
                score += 10
            scored.append((score, enc))
        scored.sort(key=lambda x: (-x[0], x[1].title))
        return [c.to_summary() for _, c in scored[:limit]]
