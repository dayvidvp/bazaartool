"""Welke beste keuzes markeren we op het spelscherm, en waar (HOME-195).

Posities volgen het slotraster van het spel; de maten zijn fracties van de
spelhoogte en horizontaal gecentreerd. De winkel gebruikt het 10-slots raster, het
bord is gecentreerd op het aantal vrijgespeelde slots (4/6/8/10, HOME-203). Kaarten
zonder bekende socket (OCR/handmatig) en skills/encounters krijgen geen kader
maar een regel in de banner: hun plek op het scherm is niet bekend.

Het beste bord (HOME-196) verschijnt als strook onder de bordrij, op hetzelfde
raster: elk vak staat recht onder de plek waar dat item hoort.
"""

from __future__ import annotations

from typing import Any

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


def _board_grid(state: dict[str, Any], target: list[dict[str, Any]] = ()) -> int:
    """Aantal bordslots waarop het spel de bordrij centreert (startborden < 10)."""
    grid = state.get("max_board_slots") or GRID
    for o in state.get("board") or []:
        if isinstance(o.get("socket"), int):
            grid = max(grid, o["socket"] + (o.get("slots") or 1))
    for t in target:
        grid = max(grid, t["slot_start"] + (t.get("slots") or 1))
    return max(1, min(GRID, grid))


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


def _board_plan(state: dict[str, Any], opt: dict[str, Any]) -> tuple[dict | None, list]:
    """Doelindeling van het bord, plus kaders om items die naar de stash moeten."""
    target = opt.get("recommended_board") or []
    if not target or (opt.get("score_delta") or 0) <= 0 or state.get("phase") in _NO_PLAN_PHASES:
        return None, []
    board = {o.get("instance_id"): o for o in state.get("board") or []}
    stash = {o.get("instance_id") for o in state.get("stash") or []}
    # Cache kan achterlopen: een plan met verkochte items tonen we niet.
    if any(t.get("instance_id") not in board and t.get("instance_id") not in stash for t in target):
        return None, []

    items: list[dict[str, Any]] = []
    for t in target:
        current = board.get(t.get("instance_id"))
        if current is None:
            tone, note = "stash", tr("marks.from_stash")
        elif current["socket"] != t["slot_start"]:
            tone, note = "best", tr("marks.from_slot", slot=current["socket"] + 1)
        else:
            tone, note = "skip", tr("marks.stays")
        items.append(
            {"row": "plan", "socket": t["slot_start"], "slots": t.get("slots") or 1,
             "text": f"{t.get('title', '')}\n{note}", "tone": tone}
        )

    grid = _board_grid(state, target)
    for item in items:
        item["grid"] = grid
    kept = {t.get("instance_id") for t in target}
    leaving = [
        {"row": "board", "socket": o["socket"], "slots": o.get("slots") or 1, "grid": grid,
         "text": tr("marks.to_stash"), "tone": "stash", "inside": True}
        for iid, o in board.items()
        if iid not in kept
    ]
    # Vergeleken met de actuele state: zodra het bord klopt verdwijnt de strook.
    if not leaving and all(item["tone"] == "skip" for item in items):
        return None, []
    title = tr("marks.plan_title", delta=f"{opt['score_delta']:g}")
    return {"title": title, "grid": grid, "items": items}, leaving


def best_marks(state: dict[str, Any], recs: dict[str, Any]) -> dict[str, Any]:
    """Kaders (met positie) en bannerregels voor de huidige state."""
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
                 "grid": _board_grid(state), "text": tr("marks.best_target"), "tone": _tone(top)}
            )
        elif top.get("title"):
            banner.append(_line("marks.target_line", top))

    marks: dict[str, Any] = {"frames": frames, "banner": banner}
    plan, leaving = _board_plan(state, recs.get("optimization") or {})
    if plan:
        marks["plan"] = plan
        frames.extend(leaving)
    return marks
