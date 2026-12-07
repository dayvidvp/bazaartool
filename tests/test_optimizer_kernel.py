"""Regressietest voor de optimizer-kernel (HOME-187).

De precompute-tabellen in ``backend/optimizer.py`` mogen de scores en de
bordvolgorde niet veranderen. Deze tests vergelijken de versnelde kernel met een
onafhankelijke, ongecachte referentie-implementatie van ``score_board_order``
(letterlijk de oude berekening) en met een brute-force volgordezoektocht op een
vaste set boards.
"""

from __future__ import annotations

import itertools
import os
import unittest

os.environ["BAZAAR_NO_MONO"] = "1"

from backend.config import GAME_DATA_DB
from backend.gamedata import GameData
from backend.log_watcher import OwnedItem
from backend.optimizer import (
    PRODUCER_PAIRS,
    _BoardScoring,
    _build_meta_counts,
    _card_matches_note,
    _has_neighbor_self_charge,
    _rule_weight,
    _skill_target_index,
    _targets_for_rule,
    card_matches_condition,
    compute_item_combat_power,
    optimize_placement,
    score_board_order,
)

BOARD_TITLES = (
    "Marbles",
    "Yo-Yo",
    "Shadowed Cloak",
    "Cutting Board",
    "Metronome",
    "Heels",
    "Red Button",
    "Thrusters",
    "RAMPage Module",
    "Assembly Line",
    "Swash Buckle",
    "Synth",
    "Boombox",
    "Focused Core",
    "Pendulum",
    "Wolf Mask",
    "Inertial Dampener",
    "Private Jet",
)

SKILL_TITLES = ("Right-Handed", "Left Eye", "Ice Smasher")

SLOT_EFFECTS = {0: "Heated", 2: "Chilled", 4: "Note_A", 6: "Note_F"}


def _reference_score(
    order: list[tuple[OwnedItem, object]],
    meta_counts: dict[str, int] | None = None,
    skills: list | None = None,
    slot_effects: dict[int, str] | None = None,
    slot_starts: list[int] | None = None,
) -> tuple[float, float, float, float]:
    """De ongecachte berekening van vóór HOME-187, één op één."""
    n = len(order)
    if n == 0:
        return (0.0, 0.0, 0.0, 0.0)

    if slot_starts is not None and len(slot_starts) == n:
        starts = list(slot_starts)
    else:
        starts = []
        cur_s = 0
        for _, c in order:
            starts.append(cur_s)
            cur_s += max(1, c.slots)

    pos_score = 0.0
    for i, (_owned_i, card_i) in enumerate(order):
        for rule in card_i.positional_rules:
            if not rule.is_combat:
                continue
            for j in _targets_for_rule(i, n, rule, slot_starts=starts, order=order):
                owned_j, card_j = order[j]
                if j == i and not rule.include_origin:
                    continue
                if card_matches_condition(card_j, rule.condition, owned_j.tier):
                    pos_score += _rule_weight(rule, owned_j, card_j)

    for i in range(n - 1):
        c1 = order[i][1]
        c2 = order[i + 1][1]
        if (
            starts[i] + c1.slots == starts[i + 1]
            and _has_neighbor_self_charge(c1)
            and _has_neighbor_self_charge(c2)
        ):
            pos_score += 28.0

    if slot_effects:
        board_refs_heated = any(
            "Heated" in c.references or "HeatedReference" in c.hidden_tags
            for _, c in order
        )
        board_refs_chilled = any(
            "Chilled" in c.references or "ChilledReference" in c.hidden_tags
            for _, c in order
        )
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
                        8.0, compute_item_combat_power(owned_i, card_i, meta_counts) * 0.12
                    )

    syn_score = 0.0
    if skills:
        for sk in skills:
            for rule in sk.positional_rules:
                if not rule.is_combat or rule.target_mode not in ("LeftMostCard", "RightMostCard"):
                    continue
                idx = _skill_target_index(order, rule)
                if idx is None:
                    continue
                _owned_t, card_t = order[idx]
                ench_q = (
                    0.35
                    if _owned_t.enchantment in ("Shiny", "Obsidian", "Deadly", "Radiant")
                    else (0.20 if _owned_t.enchantment else 0.0)
                )
                q = (
                    1.0
                    + (0.45 if card_t.has_self_charge_trigger else 0.0)
                    + (0.35 if card_t.has_scaling else 0.0)
                    + ench_q
                    + min(0.5, 2500.0 / max(1500, card_t.cooldown_ms or 5000))
                )
                pos_score += (14.0 * q) * rule.polarity
                edge_bonus = 5.0 if rule.condition is None else 1.5
                if (rule.target_mode == "LeftMostCard" and idx == 0) or (
                    rule.target_mode == "RightMostCard" and idx == n - 1
                ):
                    pos_score += edge_bonus * rule.polarity

            for srule in sk.section_rules:
                if not srule.is_combat:
                    continue
                matched_cnt = sum(
                    1
                    for o, c in order
                    if card_matches_condition(c, srule.condition, o.tier)
                )
                if matched_cnt > 0:
                    extra = (
                        1.5
                        if srule.attribute
                        in (
                            "CooldownMax",
                            "PercentCooldownReduction",
                            "FlatCooldownReduction",
                            "DamageAmount",
                            "BurnApplyAmount",
                            "PoisonApplyAmount",
                            "Lifesteal",
                            "CritChance",
                        )
                        else 0.0
                    )
                    syn_score += min(36.0, matched_cnt * (7.5 + extra)) * srule.polarity

    tag_counts: dict[str, int] = {}
    all_produces: set[str] = set()
    all_references: set[str] = set()
    power_score = 0.0

    for owned, card in order:
        power_score += compute_item_combat_power(owned, card, meta_counts)
        for t in card.tags:
            if t != "Loot":
                tag_counts[t] = tag_counts.get(t, 0) + 1
        all_produces.update(card.produces)
        all_references.update(card.references)

    for t, cnt in tag_counts.items():
        if cnt >= 2:
            syn_score += (cnt - 1) * 3.2
        if t in all_references:
            syn_score += cnt * 2.5

    for prod, ref in PRODUCER_PAIRS:
        if prod in all_produces and ref in all_references:
            syn_score += 5.5

    total = pos_score + syn_score + power_score
    return (total, pos_score, syn_score, power_score)


class TestOptimizerKernel(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gamedata = GameData(GAME_DATA_DB)
        assert cls.gamedata.loaded, "GameData.db is required for tests"
        cls.skills = []
        for title in SKILL_TITLES:
            sk = cls.gamedata.get_skill_by_title(title)
            if sk is not None:
                cls.skills.append(sk)
        assert cls.skills, "Geen skills met positie-regels gevonden"

    def _owned(
        self,
        iid: str,
        title: str,
        *,
        tier: str = "Bronze",
        enchantment: str = "",
        section: str = "Player",
        socket: int = 0,
    ) -> OwnedItem:
        card = self.gamedata.get_item_by_title(title)
        self.assertIsNotNone(card, f"Item niet gevonden: {title}")
        return OwnedItem(
            instance_id=iid,
            template_id=card.id,
            title=card.title,
            size=card.size,
            slots=card.slots,
            tier=tier,
            socket=socket,
            section=section,
            enchantment=enchantment,
        )

    def _order(self, owned: list[OwnedItem]) -> list[tuple[OwnedItem, object]]:
        out = []
        for o in owned:
            card = self.gamedata.get_effective_item(o.template_id, o.enchantment)
            self.assertIsNotNone(card)
            out.append((o, card))
        return out

    def _check_order(
        self,
        owned: list[OwnedItem],
        *,
        skills: list | None = None,
        slot_effects: dict[int, str] | None = None,
        slot_starts: list[int] | None = None,
        meta_counts: dict[str, int] | None = None,
    ) -> None:
        order = self._order(owned)
        expected = _reference_score(
            order,
            meta_counts,
            skills=skills,
            slot_effects=slot_effects,
            slot_starts=slot_starts,
        )
        primed = _BoardScoring(
            meta_counts=meta_counts,
            pairs=order,
            skills=skills,
        )
        for ctx in (None, primed):
            got = score_board_order(
                order,
                meta_counts,
                skills=skills,
                slot_effects=slot_effects,
                slot_starts=slot_starts,
                ctx=ctx,
            )
            self.assertEqual(got, expected, f"score wijkt af (ctx={ctx is not None})")
        # Tweede aanroep met dezelfde ctx moet exact hetzelfde geven (memo).
        again = score_board_order(
            order,
            meta_counts,
            skills=skills,
            slot_effects=slot_effects,
            slot_starts=slot_starts,
            ctx=primed,
        )
        self.assertEqual(again, expected, "score wijkt af bij hergebruik van de ctx")

    def test_scores_match_reference_for_fixed_boards(self) -> None:
        """Elke vaste boardvolgorde geeft exact dezelfde score als de oude berekening."""
        boards = [
            ["Marbles", "Yo-Yo"],
            ["Shadowed Cloak", "Cutting Board", "Metronome"],
            ["Heels", "Red Button", "Thrusters"],
            ["Assembly Line", "Swash Buckle", "Synth", "Boombox"],
            ["Slingshot", "Badblocker", "Pendulum", "Wolf Mask", "Inertial Dampener"],
            ["Private Jet", "Focused Core", "RAMPage Module", "Red Button"],
        ]
        for titles in boards:
            owned = [
                self._owned(f"b{i}", title, tier=["Bronze", "Silver", "Gold"][i % 3])
                for i, title in enumerate(titles)
            ]
            self._check_order(owned)

    def test_scores_match_reference_with_enchantments(self) -> None:
        """Enchantments (incl. Shiny/Radiant) geven dezelfde power en score."""
        owned = [
            self._owned("e0", "Marbles", tier="Gold", enchantment="Shiny"),
            self._owned("e1", "Cutting Board", tier="Silver", enchantment="Radiant"),
            self._owned("e2", "Metronome", tier="Diamond", enchantment="Obsidian"),
            self._owned("e3", "Heels", tier="Bronze", enchantment="Turbo"),
        ]
        self._check_order(owned)

    def test_scores_match_reference_with_skills(self) -> None:
        """Skill-positie- en sectieregels tellen identiek mee."""
        owned = [
            self._owned("k0", "Cutting Board"),
            self._owned("k1", "Shadowed Cloak"),
            self._owned("k2", "Metronome"),
            self._owned("k3", "Thrusters"),
        ]
        self._check_order(owned, skills=self.skills)

    def test_scores_match_reference_with_slot_effects(self) -> None:
        """Socket-effecten (Heated/Chilled/Notes) tellen identiek mee."""
        owned = [
            self._owned("s0", "Assembly Line"),
            self._owned("s1", "Swash Buckle"),
            self._owned("s2", "Boombox"),
            self._owned("s3", "Synth"),
        ]
        self._check_order(
            owned,
            skills=self.skills,
            slot_effects=SLOT_EFFECTS,
        )
        # Expliciete starts (zoals na een eerdere plaatsing) ook vergelijken.
        self._check_order(
            owned,
            skills=self.skills,
            slot_effects=SLOT_EFFECTS,
            slot_starts=[0, 3, 5, 7],
        )

    def test_all_permutations_match_reference(self) -> None:
        """Alle volgordes van een klein board geven bit-identieke scores."""
        owned = [
            self._owned("p0", "Marbles", tier="Silver"),
            self._owned("p1", "Yo-Yo", tier="Gold"),
            self._owned("p2", "Cutting Board", tier="Bronze"),
            self._owned("p3", "Thrusters", tier="Diamond"),
        ]
        pairs = self._order(owned)
        primed = _BoardScoring(pairs=pairs, skills=self.skills)
        for perm in itertools.permutations(pairs):
            order = list(perm)
            self.assertEqual(
                score_board_order(order, skills=self.skills, ctx=primed),
                _reference_score(order, skills=self.skills),
            )

    def test_optimize_placement_order_matches_bruteforce(self) -> None:
        """De gekozen bordvolgorde is dezelfde als de beste volgens de oude score."""
        owned = [
            self._owned("o0", "Marbles", socket=0),
            self._owned("o1", "Cutting Board", socket=1),
            self._owned("o2", "Metronome", socket=3),
            self._owned("o3", "Yo-Yo", socket=4),
            self._owned("o4", "Thrusters", socket=5),
        ]
        opt = optimize_placement(owned, self.gamedata, max_slots=10)

        pairs = self._order(owned)
        best_order = None
        best_score = None
        for perm in itertools.permutations(pairs):
            sc = _reference_score(list(perm))
            if best_score is None or sc[0] > best_score[0]:
                best_score = sc
                best_order = [o.instance_id for o, _ in perm]

        self.assertEqual(
            [it["instance_id"] for it in opt["recommended_board"]],
            best_order,
        )
        self.assertEqual(opt["score"], round(best_score[0], 1))

    def test_optimize_placement_full_board_score_is_reference(self) -> None:
        """Volledig board: score, positie- en synergydeel kloppen met de oude berekening."""
        owned = [
            self._owned(
                f"f{i}",
                title,
                tier=["Bronze", "Silver", "Gold", "Diamond"][i % 4],
                socket=i if i < 10 else 0,
                section="Player" if i < 10 else "Storage",
            )
            for i, title in enumerate(BOARD_TITLES[:17])
        ]
        template_ids = [o.template_id for o in owned]
        builds = [
            {"hero": "Dooley", "item_ids": template_ids[i % 5 : i % 5 + 4]}
            for i in range(245)
        ]
        meta_counts = _build_meta_counts(builds)

        first = optimize_placement(owned, self.gamedata, builds, skills=self.skills)
        second = optimize_placement(owned, self.gamedata, builds, skills=self.skills)
        self.assertEqual(first, second, "optimalisatie is niet deterministisch")

        by_iid = {o.instance_id: o for o in owned}
        board_owned = [by_iid[it["instance_id"]] for it in first["recommended_board"]]
        order = self._order(board_owned)
        starts = [int(it["slot_start"]) for it in first["recommended_board"]]
        ref = _reference_score(
            order,
            meta_counts,
            skills=self.skills,
            slot_starts=starts,
        )
        self.assertEqual(first["score"], round(ref[0], 1))
        self.assertEqual(first["positional_score"], round(ref[1], 1))
        self.assertEqual(first["synergy_score"], round(ref[2], 1))


if __name__ == "__main__":
    unittest.main()
