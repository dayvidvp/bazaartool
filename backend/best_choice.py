"""Welke beste keuzes markeren we op het spelscherm, en waar (HOME-195).

Posities volgen het 10-slots raster van het spel. Winkel en bord delen dat raster;
de maten zijn fracties van de spelhoogte en horizontaal gecentreerd. Kaarten
zonder bekende socket (OCR/handmatig) en skills/encounters krijgen geen kader
maar een regel in de banner: hun plek op het scherm is niet bekend.
"""

from __future__ import annotations

from typing import Any

from .i18n import tr

SLOT_W = 0.0979
ROW_Y = {"shop": (0.308, 0.500), "board": (0.517, 0.712)}
_COMBAT_TYPES = ("CombatEncounter", "PvpEncounter")


def mark_rect(mark: dict[str, Any], width: int, height: int) -> tuple[int, int, int, int]:
    """(x1, y1, x2, y2) van een kader binnen een spelvenster van ``width`` x ``height``."""
    pitch = SLOT_W * height
    x1 = width / 2 + (mark["socket"] - 5) * pitch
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


def best_marks(state: dict[str, Any], recs: dict[str, Any]) -> dict[str, list]:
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
                 "text": tr("marks.best_target"), "tone": _tone(top)}
            )
        elif top.get("title"):
            banner.append(_line("marks.target_line", top))

    return {"frames": frames, "banner": banner}
