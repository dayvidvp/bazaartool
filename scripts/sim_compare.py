"""Vergelijk de gestructureerde vertaling met de oude tooltip-parser (alleen items waar beide volledig slagen).

Per item: een bord met alleen dat item tegen een stootkussen, 25 s, gemiddeld over enkele seeds. Toont de items
waarvan de geleverde schade/bescherming/genezing meer dan --tol afwijkt.
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import combat_sim as cs  # noqa: E402
from backend.config import GAME_DATA_DB  # noqa: E402
from backend.gamedata import GameData  # noqa: E402


def run(spec: cs.ItemSpec, seeds: int = 6) -> tuple[float, float, float, float]:
    cs.MAX_FIGHT_S = 25.0
    dmg = shield = heal = burn = 0.0
    for sd in range(seeds):
        p = cs.CombatantSpec("P", 1000, items=[spec])
        m = cs.CombatantSpec("M", 10_000_000, items=[cs.ItemSpec(f"Dummy{i}", 60000, position=i) for i in range(3)])
        f = cs._Fight(p, m, random.Random(sd))
        f.run()
        dmg += 10_000_000 - f.sides[1].hp
        shield += f.sides[0].shield
        heal += f.sides[0].regen
        burn += f.sides[1].burn
    n = float(seeds)
    return dmg / n, shield / n, heal / n, burn / n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tol", type=float, default=0.05)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    gd = GameData(GAME_DATA_DB)
    tags = cs._all_tags(gd)
    bad = checked = 0
    items = [c for c in gd.playable_items if c.is_combat_item]
    if args.limit:
        items = items[: args.limit]
    for c in items:
        specs = {}
        for mode in (False, True):
            cs.USE_STRUCTURED = mode
            un: dict[str, int] = {}
            specs[mode] = (cs.item_spec_from_card(c, "", 0, "", un, tags), un)
        old, new = specs[False], specs[True]
        if old[1] or new[1] or not new[0].structured:
            continue
        checked += 1
        a, b = run(old[0]), run(new[0])
        worst = max((abs(x - y) / max(abs(x), abs(y), 1.0) for x, y in zip(a, b)), default=0.0)
        if worst > args.tol:
            bad += 1
            print(f"{c.title:32s} tooltip={[round(x) for x in a]} gestructureerd={[round(x) for x in b]}")
    print(f"\ngecontroleerd: {checked}, afwijkend (> {args.tol:.0%}): {bad}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
