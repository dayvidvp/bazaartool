"""Welke beste keuzes markeren we op het spelscherm, en waar (HOME-195).

Posities volgen het slotraster van het spel; de maten zijn fracties van de
spelhoogte en horizontaal gecentreerd. De winkel gebruikt het 10-slots raster, het
bord is gecentreerd op het aantal vrijgespeelde slots (4/6/8/10, HOME-203). Kaarten
zonder bekende socket (OCR/handmatig) en skills/encounters krijgen geen kader
maar een regel in de banner: hun plek op het scherm is niet bekend.

Alle bord-sockets (bord, plan, kaders) zijn absoluut op het 10-raster; de optimizer
geeft relatieve slots, die met ``board_offset`` worden omgezet (HOME-226).

Het beste bord (HOME-196) verschijnt als strook onder de bordrij, op hetzelfde
raster: elk vak staat recht onder de plek waar dat item hoort. Alle
verplaatsingen krijgen een stapnummer en komen in ``marks["moves"]`` (HOME-233);
de renderer tekent daar pijlen voor.

Alleen echte verplaatsingen krijgen een kader en een stapnummer (HOME-239):
items die enkel opschuiven omdat er iets tussen of voor wordt gezet of
weggehaald, houden hun relatieve volgorde (LIS) en schuiven in het spel vanzelf
mee.
"""

from __future__ import annotations

from typing import Any

from .config import board_offset
from .i18n import tr

SLOT_W = 0.0979
GRID = 10
# "plan" valt over de levensbalk; tijdens een gevecht blijft de strook daarom weg.
ROW_Y = {"shop": (0.308, 0.500), "board": (0.517, 0.712), "plan": (0.718, 0.778)}
_COMBAT_TYPES = ("CombatEncounter", "PvpEncounter")
_NO_PLAN_PHASES = (
    "StartRunAppState",
    "CombatState",
    "PVPCombatState",
    "ReplayState",
    "EndRunDefeatState",
    "EndRunVictoryState",
)


def mark_rect(mark: dict[str, Any], width: int, height: int) -> tuple[int, int, int, int]:
    """(x1, y1, x2, y2) van een kader binnen een spelvenster van ``width`` x ``height``."""
    pitch = SLOT_W * height
    grid = mark.get("grid") or GRID
    x1 = width / 2 + (mark["socket"] - grid / 2) * pitch
    y1, y2 = ROW_Y[mark["row"]]
    return round(x1), round(y1 * height), round(x1 + mark["slots"] * pitch), round(y2 * height)


def _tone(rec: dict[str, Any]) -> str:
    return "skip" if rec.get("verdict_level") == "skip" else "best"


def _first_offered(recs: list[dict[str, Any]], offered: list[dict[str, Any]]):
    """Hoogst gerankte aanbeveling die nu nog wordt aangeboden (cache kan achterlopen)."""
    by_id = {o.get("template_id"): o for o in offered}
    for rec in recs:
        if rec.get("template_id") in by_id:
            return rec, by_id[rec["template_id"]]
    return None, None


def _line(key: str, rec: dict[str, Any]) -> dict[str, str]:
    text = tr(key, title=rec.get("title", ""))
    if rec.get("win_rate") is not None:
        text += " · " + tr("marks.win", pct=round(rec["win_rate"] * 100))
    if _tone(rec) == "skip":
        text += " · " + str(rec.get("verdict", ""))
    return {"text": text, "tone": _tone(rec)}


def _lis_keep(entries: list[dict[str, Any]]) -> set[Any]:
    """Instance-ids van de langste stijgende deelrij van huidige sockets.

    ``entries`` staat in doelvolgorde (op ``slot_start``). Bij gelijke lengte
    wint de deelrij met de meeste items die al exact op hun doelsocket staan.
    """
    n = len(entries)
    if not n:
        return set()
    on_target = [
        1 if e["current"]["socket"] == e["socket"] else 0 for e in entries
    ]
    # dp[i] = (lengte, aantal al op doel, voorganger)
    dp: list[list[int]] = [[1, on_target[i], -1] for i in range(n)]
    for i in range(n):
        for j in range(i):
            if entries[j]["current"]["socket"] < entries[i]["current"]["socket"]:
                cand_len = dp[j][0] + 1
                cand_on = dp[j][1] + on_target[i]
                if (cand_len, cand_on) > (dp[i][0], dp[i][1]):
                    dp[i] = [cand_len, cand_on, j]
    best = 0
    for i in range(1, n):
        if (dp[i][0], dp[i][1]) > (dp[best][0], dp[best][1]):
            best = i
    keep: set[Any] = set()
    i = best
    while i != -1:
        keep.add(entries[i]["target"].get("instance_id"))
        i = dp[i][2]
    return keep


def _board_plan(
    state: dict[str, Any], opt: dict[str, Any]
) -> tuple[dict | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Doelindeling van het bord, plus kaders en moves voor alle verplaatsingen.

    Stapvolgorde: eerst bord-items naar de stash (maakt plek vrij), dan items uit
    de stash, dan bordverschuivingen van links naar rechts op doelsocket. Kaders,
    moves en plan-items van dezelfde verplaatsing delen hetzelfde stapnummer.
    Items die hun relatieve volgorde houden (LIS) schuiven vanzelf mee en krijgen
    alleen de notitie "schuift mee" in de planstrook (HOME-239).
    """
    target = opt.get("recommended_board") or []
    if not target or (opt.get("score_delta") or 0) <= 0 or state.get("phase") in _NO_PLAN_PHASES:
        return None, [], []
    board = {o.get("instance_id"): o for o in state.get("board") or []}
    stash = {o.get("instance_id") for o in state.get("stash") or []}
    # Cache kan achterlopen: een plan met verkochte items tonen we niet.
    if any(t.get("instance_id") not in board and t.get("instance_id") not in stash for t in target):
        return None, [], []

    offset = board_offset(state.get("max_board_slots") or opt.get("max_slots"))
    grid = GRID
    kept = {t.get("instance_id") for t in target}

    def item_title(entry: dict[str, Any], iid: Any) -> str:
        return str(entry.get("title") or entry.get("template_id") or iid or "")

    def board_pos(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "row": "board",
            "socket": entry["socket"],
            "slots": entry.get("slots") or 1,
            "grid": grid,
        }

    to_stash = sorted(
        (o for iid, o in board.items() if iid not in kept),
        key=lambda o: (o.get("socket", 0), str(o.get("instance_id"))),
    )
    from_stash: list[dict[str, Any]] = []
    board_entries: list[dict[str, Any]] = []
    for t in target:
        iid = t.get("instance_id")
        current = board.get(iid)
        absolute = offset + t["slot_start"]
        if current is None:
            from_stash.append({"target": t, "socket": absolute})
        else:
            board_entries.append({"target": t, "socket": absolute, "current": current})
    from_stash.sort(key=lambda e: (e["socket"], str(e["target"].get("instance_id"))))

    # Bord-items in doelvolgorde: de LIS houdt zijn relatieve volgorde en schuift
    # in het spel vanzelf mee; alleen items daarbuiten zijn echte verplaatsingen.
    board_entries.sort(
        key=lambda e: (e["target"]["slot_start"], str(e["target"].get("instance_id")))
    )
    keep_ids = _lis_keep(board_entries)
    shifting = [
        e for e in board_entries if e["target"].get("instance_id") not in keep_ids
    ]
    shifts_along = [
        e for e in board_entries
        if e["target"].get("instance_id") in keep_ids
        and e["current"]["socket"] != e["socket"]
    ]
    # Fallback (HOME-239): volgorde behouden, niets erbij of eraf, maar toch
    # niet op de doelsocket (bv. gaten dichtschuiven) -> toon de verschuivingen.
    if not to_stash and not from_stash and not shifting and shifts_along:
        shifting = list(shifts_along)
    shifting.sort(key=lambda e: (e["socket"], str(e["target"].get("instance_id"))))

    moves: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    steps: dict[Any, int] = {}
    step = 0

    for o in to_stash:
        step += 1
        iid = o.get("instance_id")
        frames.append(
            {"row": "board", "socket": o["socket"], "slots": o.get("slots") or 1,
             "grid": grid, "text": tr("marks.move", src=o["socket"] - offset + 1, dst="S"), "tone": "stash",
             "inside": True, "step": step}
        )
        moves.append(
            {"step": step, "title": item_title(o, iid), "tone": "stash",
             "from": board_pos(o), "to": {"row": "stash"}}
        )
    for e in from_stash:
        step += 1
        t = e["target"]
        iid = t.get("instance_id")
        steps[iid] = step
        moves.append(
            {"step": step, "title": item_title(t, iid), "tone": "stash",
             "from": {"row": "stash"},
             "to": {"row": "board", "socket": e["socket"],
                    "slots": t.get("slots") or 1, "grid": grid}}
        )
    for e in shifting:
        step += 1
        t = e["target"]
        current = e["current"]
        iid = t.get("instance_id")
        steps[iid] = step
        # Plaatsnummer voor de speler: 1 = meest linkse vrijgespeelde slot.
        frames.append(
            {"row": "board", "socket": current["socket"],
             "slots": current.get("slots") or 1, "grid": grid,
             "text": tr("marks.move", src=current["socket"] - offset + 1, dst=e["socket"] - offset + 1),
             "tone": "best", "inside": True, "step": step}
        )
        moves.append(
            {"step": step, "title": item_title(t, iid), "tone": "best",
             "from": board_pos(current),
             "to": {"row": "board", "socket": e["socket"],
                    "slots": t.get("slots") or 1, "grid": grid}}
        )

    # Vergeleken met de actuele state: zodra alles blijft verdwijnt de strook.
    if not moves:
        return None, [], []

    items: list[dict[str, Any]] = []
    for t in target:
        iid = t.get("instance_id")
        current = board.get(iid)
        absolute = offset + t["slot_start"]
        if iid not in steps:
            if current is not None and current["socket"] != absolute:
                tone, note = "skip", tr("marks.shifts")
            else:
                tone, note = "skip", tr("marks.stays")
        elif current is None:
            tone, note = "stash", tr("marks.move", src="S", dst=absolute - offset + 1)
        else:
            tone, note = "best", tr("marks.move", src=current["socket"] - offset + 1, dst=absolute - offset + 1)
        item = {"row": "plan", "socket": absolute, "slots": t.get("slots") or 1,
                "grid": grid, "text": f"{t.get('title', '')}\n{note}", "tone": tone}
        if iid in steps:
            item["step"] = steps[iid]
        items.append(item)

    title = tr("marks.plan_title", delta=f"{opt['score_delta']:g}")
    return {"title": title, "grid": grid, "items": items}, frames, moves


def best_marks(state: dict[str, Any], recs: dict[str, Any]) -> dict[str, Any]:
    """Kaders (met positie), bannerregels en verplaatsingen voor de huidige state."""
    frames: list[dict[str, Any]] = []
    banner: list[dict[str, str]] = []
    # Een open stash ligt over de winkelrij heen.
    shop_visible = not state.get("stash_open")

    rec, offer = _first_offered(recs.get("recommendations") or [], state.get("offered_items") or [])
    if rec:
        if shop_visible and offer.get("socket") is not None:
            label = tr("marks.best_item")
            if _tone(rec) == "skip":
                label += " · " + str(rec.get("verdict", ""))
            frames.append(
                {"row": "shop", "socket": offer["socket"], "slots": rec.get("slots") or 1,
                 "text": label, "tone": _tone(rec)}
            )
        else:
            banner.append(_line("marks.item_line", rec))

    rec, _ = _first_offered(recs.get("skill_recommendations") or [], state.get("offered_skills") or [])
    if rec:
        banner.append(_line("marks.skill_line", rec))

    rec, _ = _first_offered(
        recs.get("encounter_recommendations") or [], state.get("offered_encounters") or []
    )
    if rec:
        key = "marks.opponent_line" if rec.get("card_type") in _COMBAT_TYPES else "marks.choice_line"
        banner.append(_line(key, rec))

    advice = recs.get("upgrade_advice") or {}
    if advice.get("active") and advice.get("recommendations"):
        top = advice["recommendations"][0]
        owned = next(
            (o for o in state.get("board") or [] if o.get("instance_id") == top.get("instance_id")),
            None,
        )
        if owned:
            frames.append(
                {"row": "board", "socket": owned["socket"], "slots": owned.get("slots") or 1,
                 "grid": GRID, "text": tr("marks.best_target"), "tone": _tone(top)}
            )
        elif top.get("title"):
            banner.append(_line("marks.target_line", top))

    plan, board_frames, moves = _board_plan(state, recs.get("optimization") or {})
    if plan:
        frames.extend(board_frames)
    marks: dict[str, Any] = {"frames": frames, "banner": banner, "moves": moves}
    if plan:
        marks["plan"] = plan
    return marks
