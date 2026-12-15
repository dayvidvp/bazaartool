"""Meet de dekking van de gevechtssimulator.

Aandeel combat-items, skills en monsters waarvan alle gevechtseffecten gesimuleerd worden.
Gebruik:  python scripts/sim_coverage.py [--tooltip] [--why N]
  --tooltip  meet de oude aanpak (alleen tooltip-tekst) ter vergelijking
  --why N    toon de N meest voorkomende redenen voor "niet gesimuleerd" (gestructureerde vertaler)
"""
from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import combat_sim as cs  # noqa: E402
from backend import sim_structured  # noqa: E402
from backend.config import GAME_DATA_DB  # noqa: E402
from backend.gamedata import GameData  # noqa: E402


def measure(gd: GameData) -> dict[str, tuple[int, int]]:
    tags = cs._all_tags(gd)
    items = [c for c in gd.playable_items if c.is_combat_item]
    ok = 0
    for c in items:
        un: dict[str, int] = {}
        cs.item_spec_from_card(c, "", 0, "", un, tags)
        ok += 0 if un else 1
    sks = list(gd.playable_skills)
    sk_ok = 0
    for s in sks:
        un = {}
        cs._skill_triggers(s, un, tags)
        sk_ok += 0 if un else 1
    ms = [m for m in gd.monsters_by_encounter_id.values() if m.items or m.skills]
    mo_ok = sum(0 if cs.from_monster(m, gd).unsupported else 1 for m in ms)
    return {"items": (ok, len(items)), "skills": (sk_ok, len(sks)), "monsters": (mo_ok, len(ms))}


def why(gd: GameData, top: int) -> None:
    reasons: collections.Counter[str] = collections.Counter()
    for c in gd.playable_items:
        if not c.is_combat_item or not c.structure:
            continue
        for tier in c.tier_attributes or {c.starting_tier: {}}:
            attrs = cs._attrs_for_tier(c.tier_attributes, tier, c.starting_tier)
            b = sim_structured.build(c.structure, tier, attrs, title=c.title)
            for u in b.unsupported:
                reasons[u.split(": ", 1)[-1]] += 1
            break  # één tier per kaart is genoeg voor de verdeling
    for r, n in reasons.most_common(top):
        print(f"{n:5d}  {r}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tooltip", action="store_true")
    ap.add_argument("--why", type=int, default=0)
    args = ap.parse_args()
    if args.tooltip:
        cs.USE_STRUCTURED = False
    gd = GameData(GAME_DATA_DB)
    for name, (ok, total) in measure(gd).items():
        print(f"{name}: {ok}/{total} = {100 * ok / max(1, total):.1f}%")
    if args.why:
        print("\nTop redenen (structureel):")
        why(gd, args.why)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
