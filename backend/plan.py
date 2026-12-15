"""Genummerd stappenplan per scherm (HOME-214).

Bouwt voor het huidige scherm (winkel, event, padkeuze, pedestal) één genummerde lijst
stappen in volledige zinnen. De stappen komen uit:

- het aankoopplan van HOME-208 (``build_purchase_plan``);
- reroll-, verkoop- en enchantmentadvies van HOME-212 (``shop_advice``);
- de event-/padkeuzes gewaardeerd in winstkanspunten van HOME-213 (``choice_value``);
- het beste bord (``optimization`` uit ``optimizer``).

Iedere stap heeft een ``type``, ``text``, korte ``reason``, ``targets`` (items/keuzes),
eventueel ``positions`` voor de markeringen op het scherm en, waar beschikbaar, het
verschil in winstkans (``win_chance_delta``). Teksten zijn tweetalig via ``i18n``.

Idee naar voorbeeld van bazaar-companion (MIT, Egecan33/bazaar-companion ``src/view.mjs``);
de implementatie is eigen werk bovenop de bestaande modules.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Sequence

from . import choice_value, shop_advice
from .combat_sim import from_run_state
from .config import board_offset
from .gamedata import ENCHANTMENT_NAMES
from .i18n import get_language, t as _translate

PLAN_SHOP_BUDGET_MS = 120.0
PLAN_CHOICE_BUDGET_MS = 150.0
PLAN_RUNS = 60
_EPS = 1e-9


# ---------------------------------------------------------------------------
# Hulpfuncties: state, vertaling, stap-opbouw
# ---------------------------------------------------------------------------


def _t(key: str, lang: str | None = None, **params: Any) -> str:
    return _translate(key, lang or get_language(), **params)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _item_get(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _skill_id(skill: Any) -> str:
    if isinstance(skill, dict):
        return str(skill.get("template_id") or skill.get("id") or "")
    return str(getattr(skill, "template_id", "") or getattr(skill, "id", "") or "")


def _snapshot(state: Any) -> SimpleNamespace:
    """Kopie van de velden die het plan nodig heeft (werkt met RunState, snapshot of dict)."""
    max_slots = _get(state, "max_board_slots", None)
    if max_slots is None:
        max_slots = _get(state, "max_slots", 10)
    try:
        max_slots = int(max_slots or 10)
    except (TypeError, ValueError):
        max_slots = 10
    current = _get(state, "current_encounter", None)
    choice_ctx = _get(state, "choice_context", None) or {}
    return SimpleNamespace(
        hero=str(_get(state, "hero", "") or ""),
        day=int(_get(state, "day", 1) or 1),
        level=int(_get(state, "level", 1) or 1),
        xp_into_level=int(_get(state, "xp_into_level", 0) or 0),
        gold=_get(state, "gold", None),
        health=_get(state, "health", None),
        health_max=_get(state, "health_max", None),
        max_board_slots=max_slots,
        phase=str(_get(state, "phase", "") or ""),
        board=list(_get(state, "board", None) or []),
        stash=list(_get(state, "stash", None) or []),
        skills=list(_get(state, "skills", None) or []),
        slot_effects=dict(_get(state, "slot_effects", None) or {}),
        offered_items=list(_get(state, "offered_items", None) or []),
        offered_skills=list(_get(state, "offered_skills", None) or []),
        offered_encounters=list(_get(state, "offered_encounters", None) or []),
        current_encounter=dict(current) if isinstance(current, dict) else current,
        choice_context=dict(choice_ctx) if isinstance(choice_ctx, dict) else {},
        reroll_cost=_get(state, "reroll_cost", None),
        rerolls_remaining=_get(state, "rerolls_remaining", None),
        stash_open=bool(_get(state, "stash_open", False)),
    )


def _pct(delta: float | None, *, signed: bool = True) -> str:
    if delta is None:
        return "?"
    value = float(delta) * 100.0
    return f"{value:+.1f}" if signed else f"{value:.1f}"


def _step(
    screen: str,
    stype: str,
    text: str,
    reason: str = "",
    *,
    delta: float | None = None,
    targets: list[dict[str, Any]] | None = None,
    positions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "type": stype,
        "text": text,
        "reason": reason or "",
        "win_chance_delta": None if delta is None else round(float(delta), 4),
        "targets": targets or [],
        "positions": positions or [],
        "screen": screen,
    }


def _finalize(steps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for step in steps:
        if not step or not step.get("text"):
            continue
        step = {"order": len(out) + 1, **step}
        out.append(step)
    return out


def _target(
    kind: str,
    *,
    title: str = "",
    template_id: str | None = None,
    instance_id: str | None = None,
    slot: int | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "title": title,
        "template_id": template_id,
        "instance_id": instance_id,
        "slot": slot,
    }


# ---------------------------------------------------------------------------
# Posities voor markers (zelfde vorm als best_choice.best_marks)
# ---------------------------------------------------------------------------


def _board_grid(snap: SimpleNamespace, target_positions: Sequence[dict[str, Any]] = ()) -> int:
    """Bord-sockets zijn absoluut op het 10-raster (HOME-226): het raster is altijd 10."""
    return 10


def _rel_slot(snap: SimpleNamespace, socket: Any) -> int | None:
    """Plaatsnummer voor de speler (1 = meest linkse vrijgespeelde slot)."""
    return socket - _offset(snap) + 1 if isinstance(socket, int) else None


def _offset(snap: SimpleNamespace) -> int:
    return board_offset(snap.max_board_slots)


def _offer_positions(snap: SimpleNamespace, template_id: str | None, slot: int | None, slots: int) -> list[dict[str, Any]]:
    positions: list[dict[str, Any]] = []
    if template_id:
        for offer in snap.offered_items:
            if str(_item_get(offer, "template_id", "")) != str(template_id):
                continue
            sock = _item_get(offer, "socket")
            if isinstance(sock, int):
                offer_slots = int(_item_get(offer, "slots", None) or slots or 1)
                positions.append(
                    {"row": "shop", "socket": sock, "slots": offer_slots, "grid": 10}
                )
            break
    if slot is not None:
        positions.append(
            {"row": "plan", "socket": _offset(snap) + int(slot), "slots": int(slots or 1), "grid": _board_grid(snap)}
        )
    return positions


def _board_item_positions(snap: SimpleNamespace, instance_id: str | None, template_id: str | None = None) -> list[dict[str, Any]]:
    for item in snap.board:
        iid = _item_get(item, "instance_id")
        tid = _item_get(item, "template_id")
        match = (instance_id and iid == instance_id) or (
            not instance_id and template_id and tid == template_id
        )
        if not match:
            continue
        sock = _item_get(item, "socket")
        if isinstance(sock, int):
            return [
                {
                    "row": "board",
                    "socket": sock,
                    "slots": int(_item_get(item, "slots", 1) or 1),
                    "grid": _board_grid(snap),
                }
            ]
    return []


# ---------------------------------------------------------------------------
# Schermdetectie
# ---------------------------------------------------------------------------


def _encounter_card_type(gamedata: Any, template_id: str) -> str:
    if gamedata is None or not template_id:
        return ""
    try:
        enc = gamedata.get_encounter(template_id)
    except Exception:
        enc = None
    return str(getattr(enc, "card_type", "") or "") if enc is not None else ""


def detect_screen(state: Any, gamedata: Any = None, recs: dict[str, Any] | None = None) -> str:
    """Bepaal welk scherm nu om een stappenplan vraagt."""
    snap = _snapshot(state)
    kind = str((snap.choice_context or {}).get("kind") or "")
    phase = snap.phase or ""
    if snap.offered_items or snap.offered_skills or kind in ("item_shop", "skill_shop"):
        return "shop"
    if snap.offered_encounters:
        card_types = [
            _encounter_card_type(gamedata, str(_item_get(e, "template_id", "") or ""))
            for e in snap.offered_encounters
        ]
        if kind == "event" or any(c == "TCardEncounterStep" for c in card_types):
            return "event"
        if (
            kind in ("shop_choice", "encounter")
            or phase in ("ChoiceState", "EncounterState")
            or not snap.current_encounter
        ):
            return "path"
    if kind == "event":
        return "event"
    if kind == "pedestal" or phase == "PedestalState":
        return "pedestal"
    if recs and (recs.get("purchase_plan") or {}).get("steps"):
        return "shop"
    return "none"


# ---------------------------------------------------------------------------
# Spelersspec en event-/padwaardering
# ---------------------------------------------------------------------------


def _player_spec(snap: SimpleNamespace, gamedata: Any):
    if gamedata is None or not snap.board:
        return None
    try:
        board = [
            SimpleNamespace(
                template_id=str(_item_get(it, "template_id", "") or ""),
                tier=str(_item_get(it, "tier", "") or ""),
                enchantment=str(_item_get(it, "enchantment", "") or ""),
                socket=_item_get(it, "socket", None),
            )
            for it in snap.board
            if _item_get(it, "template_id")
        ]
        run_state = SimpleNamespace(
            hero=snap.hero or "Speler",
            board=board,
            skills=[{"template_id": sid} for sid in (_skill_id(s) for s in snap.skills) if sid],
            slot_effects=dict(snap.slot_effects or {}),
            health_max=snap.health_max or snap.health,
            health=snap.health,
        )
        return from_run_state(run_state, gamedata)
    except Exception:
        return None


def _option_dict(entry: Any) -> dict[str, Any]:
    if isinstance(entry, dict):
        return {
            "id": entry.get("template_id") or entry.get("id") or "",
            "title": entry.get("title") or entry.get("template_id") or "",
            "description": entry.get("description") or entry.get("text") or "",
        }
    oid = str(getattr(entry, "id", "") or getattr(entry, "template_id", "") or "")
    return {
        "id": oid,
        "title": str(getattr(entry, "title", "") or oid),
        "description": str(getattr(entry, "description", "") or ""),
    }


def _value_choices(
    snap: SimpleNamespace,
    gamedata: Any,
    options: Sequence[dict[str, Any]],
    *,
    budget_ms: float = PLAN_CHOICE_BUDGET_MS,
) -> list[Any]:
    if not options:
        return []
    ctx = choice_value.ValuationContext(
        gamedata=gamedata,
        player=_player_spec(snap, gamedata),
        day=snap.day,
        level=snap.level,
        xp_into_level=snap.xp_into_level,
        gold_balance=snap.gold if isinstance(snap.gold, int) else None,
        max_hp=snap.health_max or snap.health,
        budget_ms=budget_ms,
        runs=PLAN_RUNS,
    )
    return choice_value.rate_options(options, ctx)


def _as_option_values(choice: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in choice or []:
        if isinstance(entry, dict):
            out.append(entry)
        elif hasattr(entry, "to_dict"):
            out.append(entry.to_dict())
    return out


def _part_text(part: dict[str, Any], lang: str | None) -> str:
    ptype = str(part.get("type") or "")
    if ptype == "gold":
        return _t("plan.part.gold", lang, amount=float(part.get("amount", 0) or 0))
    if ptype == "income":
        return _t(
            "plan.part.income",
            lang,
            amount=float(part.get("amount", 0) or 0),
            days=int(part.get("days", 0) or 0),
        )
    if ptype == "max_health":
        return _t("plan.part.max_health", lang, amount=float(part.get("amount", 0) or 0))
    if ptype == "xp":
        return _t("plan.part.xp", lang, amount=float(part.get("amount", 0) or 0))
    if ptype == "items":
        return _t("plan.part.items", lang, count=float(part.get("count", 0) or 0))
    if ptype == "item_buff":
        attribute = str(part.get("attribute") or "")
        return _t("plan.part.item_buff", lang, attribute=attribute)
    return str(part.get("text") or "")


def _parts_summary(parts: Sequence[dict[str, Any]], lang: str | None, limit: int = 3) -> str:
    return "; ".join(txt for txt in (_part_text(p, lang) for p in parts[:limit]) if txt)


def _detect_enchantment(snap: SimpleNamespace, explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    chunks: list[str] = []
    current = snap.current_encounter if isinstance(snap.current_encounter, dict) else {}
    if current:
        chunks.append(str(current.get("title") or ""))
        chunks.append(str(current.get("description") or ""))
    for enc in snap.offered_encounters:
        if isinstance(enc, dict):
            chunks.append(str(enc.get("title") or ""))
            chunks.append(str(enc.get("description") or ""))
    text = " ".join(chunks).lower()
    if not text:
        return None
    found = [name for name in ENCHANTMENT_NAMES if name.lower() in text]
    return found[0] if len(found) == 1 else None


# ---------------------------------------------------------------------------
# Winkel
# ---------------------------------------------------------------------------


def _offer_for_template(snap: SimpleNamespace, template_id: str | None, enchantment: str | None = None) -> dict[str, Any] | None:
    if not template_id:
        return None
    for offer in snap.offered_items:
        if str(_item_get(offer, "template_id", "")) != str(template_id):
            continue
        if enchantment is not None:
            offer_ench = str(_item_get(offer, "enchantment", "") or "")
            if offer_ench and enchantment and offer_ench != enchantment:
                continue
        return offer if isinstance(offer, dict) else {
            "template_id": _item_get(offer, "template_id"),
            "title": _item_get(offer, "title"),
            "socket": _item_get(offer, "socket"),
            "enchantment": _item_get(offer, "enchantment"),
            "tier": _item_get(offer, "tier"),
        }
    return None


def _offer_slots(gamedata: Any, snap: SimpleNamespace, template_id: str | None, offer: dict[str, Any] | None = None) -> int:
    if offer is not None:
        slots = offer.get("slots")
        if slots:
            return int(slots)
    if gamedata is not None and template_id:
        try:
            card = gamedata.get_item(template_id) or gamedata.get_effective_item(template_id, "")
        except Exception:
            card = None
        if card is not None:
            return int(getattr(card, "slots", 1) or 1)
    return 1


def _buy_reason(ps: dict[str, Any], lang: str | None) -> str:
    step_delta = ps.get("win_chance_step_delta")
    total_delta = ps.get("win_chance_delta")
    if ps.get("sim_used") and (step_delta is not None or total_delta is not None):
        if step_delta is not None:
            win = ps.get("win_chance")
            win_txt = f"{float(win) * 100:.0f}" if win is not None else "?"
            return _t("plan.reason.buy_win", lang, delta=_pct(step_delta), win=win_txt)
        return _t("plan.reason.buy_total", lang, delta=_pct(total_delta))
    if float(ps.get("economy_points") or 0.0) > _EPS:
        return _t("plan.economy_gain", lang)
    reasons = [str(r) for r in (ps.get("reasons") or []) if r]
    for reason in reversed(reasons):
        if reason and reason != _t("plan.economy_gain", lang):
            return reason
    return _t("plan.reason.board", lang)


def _shop_plan(
    snap: SimpleNamespace,
    gamedata: Any,
    recs: dict[str, Any],
    *,
    shop: dict[str, Any] | None,
    enchantment: str | None,
    lang: str | None,
) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    purchase_plan = recs.get("purchase_plan") or {}
    opt = recs.get("optimization") or {}
    if shop is None and (snap.offered_items or snap.offered_skills):
        ench = _detect_enchantment(snap, enchantment)
        try:
            shop = shop_advice.shop_advice(
                snap,
                gamedata,
                enchantment=ench,
                budget_ms=PLAN_SHOP_BUDGET_MS,
                runs=PLAN_RUNS,
                lang=lang,
            )
        except Exception:
            shop = {}

    # 1. Verkopen met een reden (maakt plaats of goud vrij).
    sold_ids: set[str] = set()
    sold_titles: set[str] = set()
    for entry in (shop or {}).get("sell") or []:
        if not entry.get("should_sell"):
            continue
        title = str(entry.get("title") or "")
        if not title:
            continue
        iid = entry.get("instance_id")
        if iid:
            sold_ids.add(str(iid))
        sold_titles.add(title)
        reason_body = str(entry.get("reason") or "").strip()
        reason = reason_body or _t("plan.reason.sell", lang)
        delta = entry.get("win_chance_delta")
        if entry.get("on_board") and delta is not None:
            delta = -abs(float(delta))
        else:
            delta = None
        steps.append(
            _step(
                "shop",
                "sell",
                _t("plan.step.sell", lang, item=title, reason=reason),
                reason,
                delta=delta,
                targets=[
                    _target(
                        "item",
                        title=title,
                        template_id=entry.get("template_id"),
                        instance_id=iid,
                        slot=_item_slot(snap, iid),
                    )
                ],
                positions=_board_item_positions(snap, iid),
            )
        )

    # 2. Aankopen uit het aankoopplan, met stash-stappen voor vervangen items.
    stash_titles: list[str] = []
    for ps in purchase_plan.get("steps") or []:
        title = str(ps.get("title") or ps.get("template_id") or "")
        if not title:
            continue
        price = ps.get("price")
        slot = ps.get("position")
        if slot is None:
            slot = ps.get("slot_start")
            slot = int(slot) + 1 if slot is not None else None
        key = "plan.step.buy_slot" if slot is not None else "plan.step.buy"
        text = _t(key, lang, item=title, slot=slot, price=price if price is not None else "?")
        offer = _offer_for_template(snap, ps.get("template_id"), ps.get("enchantment"))
        slots = _offer_slots(gamedata, snap, ps.get("template_id"), offer)
        targets = [
            _target(
                "item",
                title=title,
                template_id=ps.get("template_id"),
                instance_id=ps.get("instance_id"),
                slot=slot,
            )
        ]
        for old_title in ps.get("to_stash") or ps.get("replaces") or []:
            old_title = str(old_title or "")
            if old_title and old_title not in stash_titles and old_title not in sold_titles:
                stash_titles.append(old_title)
        step_delta = ps.get("win_chance_step_delta")
        if step_delta is None and not ps.get("sim_used"):
            step_delta = None
        steps.append(
            _step(
                "shop",
                "buy",
                text,
                _buy_reason(ps, lang),
                delta=step_delta if step_delta is not None else ps.get("win_chance_delta"),
                targets=targets,
                positions=_offer_positions(snap, ps.get("template_id"), ps.get("slot_start"), slots),
            )
        )

    # 3. Beste bord: items naar de stash of van plek wisselen.
    board_steps: list[dict[str, Any]] = []
    handled_stash = set(stash_titles)
    for old_title in stash_titles:
        board_item = next(
            (it for it in snap.board if str(_item_get(it, "title", "")) == old_title),
            None,
        )
        board_steps.append(
            _step(
                "shop",
                "to_stash",
                _t("plan.step.to_stash", lang, item=old_title),
                _t("plan.reason.board", lang),
                targets=[
                    _target(
                        "item",
                        title=old_title,
                        template_id=_item_get(board_item, "template_id") if board_item else None,
                        instance_id=_item_get(board_item, "instance_id") if board_item else None,
                        slot=_rel_slot(snap, _item_get(board_item, "socket")) if board_item else None,
                    )
                ],
                positions=_board_item_positions(
                    snap,
                    _item_get(board_item, "instance_id") if board_item else None,
                    _item_get(board_item, "template_id") if board_item else None,
                ),
            )
        )

    target_board = opt.get("recommended_board") or []
    if target_board:
        board_by_id = {str(_item_get(it, "instance_id")): it for it in snap.board if _item_get(it, "instance_id")}
        stash_by_id = {str(_item_get(it, "instance_id")): it for it in snap.stash if _item_get(it, "instance_id")}
        target_ids = {str(t.get("instance_id")) for t in target_board if t.get("instance_id")}
        for t in target_board:
            iid = str(t.get("instance_id") or "")
            if not iid or iid in sold_ids:
                continue
            title = str(t.get("title") or iid)
            slot_start = t.get("slot_start")
            slots = int(t.get("slots") or 1)
            if iid in board_by_id:
                old = board_by_id[iid]
                if slot_start is not None and _item_get(old, "socket") != _offset(snap) + int(slot_start):
                    board_steps.append(
                        _step(
                            "shop",
                            "move",
                            _t("plan.step.move_slot", lang, item=title, slot=int(slot_start) + 1),
                            _t("plan.reason.board", lang),
                            targets=[
                                _target(
                                    "item",
                                    title=title,
                                    template_id=_item_get(old, "template_id"),
                                    instance_id=iid,
                                    slot=int(slot_start) + 1,
                                )
                            ],
                            positions=[
                                {
                                    "row": "plan",
                                    "socket": _offset(snap) + int(slot_start),
                                    "slots": slots,
                                    "grid": _board_grid(snap),
                                }
                            ],
                        )
                    )
            elif iid in stash_by_id:
                old = stash_by_id[iid]
                board_steps.append(
                    _step(
                        "shop",
                        "to_board",
                        _t("plan.step.to_board", lang, item=title, slot=int(slot_start) + 1 if slot_start is not None else "?"),
                        _t("plan.reason.board", lang),
                        targets=[
                            _target(
                                "item",
                                title=title,
                                template_id=_item_get(old, "template_id"),
                                instance_id=iid,
                                slot=int(slot_start) + 1 if slot_start is not None else None,
                            )
                        ],
                        positions=(
                            [
                                {
                                    "row": "plan",
                                    "socket": _offset(snap) + int(slot_start),
                                    "slots": slots,
                                    "grid": _board_grid(snap),
                                }
                            ]
                            if slot_start is not None
                            else []
                        ),
                    )
                )
        for iid, old in board_by_id.items():
            if iid in target_ids or iid in sold_ids:
                continue
            title = str(_item_get(old, "title", "") or iid)
            if title in handled_stash or title in sold_titles:
                continue
            handled_stash.add(title)
            board_steps.append(
                _step(
                    "shop",
                    "to_stash",
                    _t("plan.step.to_stash", lang, item=title),
                    _t("plan.reason.board", lang),
                    targets=[
                        _target(
                            "item",
                            title=title,
                            template_id=_item_get(old, "template_id"),
                            instance_id=iid,
                            slot=_rel_slot(snap, _item_get(old, "socket")),
                        )
                    ],
                    positions=_board_item_positions(snap, iid),
                )
            )
    steps.extend(board_steps)

    # 4. Enchantmentadvies (als er een enchantment gekozen wordt).
    ench = (shop or {}).get("enchant") or {}
    if ench.get("verdict") == "enchant" and ench.get("best"):
        best = ench["best"]
        title = str(ench.get("best_title") or best.get("title") or "")
        if title:
            gain = ench.get("best_gain")
            steps.append(
                _step(
                    "shop",
                    "enchant",
                    _t("plan.step.enchant", lang, item=title, enchant=ench.get("enchant") or "?"),
                    _t("plan.reason.enchant", lang),
                    delta=gain,
                    targets=[
                        _target(
                            "item",
                            title=title,
                            template_id=best.get("template_id"),
                            instance_id=ench.get("best_instance_id") or best.get("instance_id"),
                            slot=_item_slot(snap, ench.get("best_instance_id") or best.get("instance_id")),
                        )
                    ],
                    positions=_board_item_positions(
                        snap, ench.get("best_instance_id") or best.get("instance_id")
                    ),
                )
            )

    # 5. Reroll-advies (altijd als er aanbod is).
    rer = (shop or {}).get("reroll") or {}
    should_reroll = bool(rer.get("should_reroll"))
    if rer.get("possible") and rer.get("verdict") not in ("unavailable", None):
        cost = rer.get("cost")
        cost_txt = cost if cost is not None else "?"
        gain = rer.get("gain")
        if should_reroll:
            text = _t("plan.step.reroll_yes", lang, cost=cost_txt)
            reason = _t("plan.reason.reroll", lang, gain=_pct(gain, signed=False), cost=cost_txt)
        else:
            text = _t("plan.step.reroll_no", lang)
            verdict = str(rer.get("verdict") or "")
            if verdict == "cannot_afford":
                reason = _t(
                    "plan.reason.cannot_afford",
                    lang,
                    cost=cost_txt,
                    gold=rer.get("gold") if rer.get("gold") is not None else "?",
                )
            elif verdict == "unknown_cost":
                reason = _t("plan.reason.no_cost", lang)
            elif cost is None:
                reason = _t("plan.reason.no_reroll_no_cost", lang)
            else:
                reason = _t("plan.reason.no_reroll", lang, cost=cost_txt)
        steps.append(
            _step(
                "shop",
                "reroll",
                text,
                reason,
                delta=gain if should_reroll and gain is not None else None,
            )
        )

    # 6. Vertrek, tenzij eerst nog rerollen.
    if not should_reroll:
        steps.append(
            _step(
                "shop",
                "leave",
                _t("plan.step.leave", lang),
                _t("plan.reason.leave", lang),
            )
        )
    return steps


def _item_slot(snap: SimpleNamespace, instance_id: Any) -> int | None:
    if not instance_id:
        return None
    for item in list(snap.board) + list(snap.stash):
        if _item_get(item, "instance_id") == instance_id:
            sock = _item_get(item, "socket")
            return sock if isinstance(sock, int) else None
    return None


# ---------------------------------------------------------------------------
# Event, padkeuze en pedestal
# ---------------------------------------------------------------------------


def _event_plan(
    snap: SimpleNamespace,
    gamedata: Any,
    recs: dict[str, Any],
    *,
    choice: Any,
    lang: str | None,
) -> list[dict[str, Any]]:
    options = [_option_dict(e) for e in snap.offered_encounters]
    rec_by_id = {
        str(r.get("template_id")): r for r in (recs.get("encounter_recommendations") or [])
    }
    values = _as_option_values(choice) if choice is not None else []
    if not values and options:
        try:
            values = [v.to_dict() for v in _value_choices(snap, gamedata, options)]
        except Exception:
            values = []
    best = values[0] if values else None
    if best is None:
        rec = next(iter(rec_by_id.values()), None)
        if rec is None:
            return []
        title = str(rec.get("title") or rec.get("template_id") or "")
        reason = str((rec.get("reasons") or [""])[0] or _t("plan.reason.encounter", lang))
        return [
            _step(
                "event",
                "choice",
                _t("plan.step.choose", lang, title=title),
                reason,
                targets=[
                    _target(
                        "choice",
                        title=title,
                        template_id=rec.get("template_id"),
                        instance_id=None,
                    )
                ],
            )
        ]
    option_id = str(best.get("option_id") or best.get("id") or "")
    rec = rec_by_id.get(option_id) or {}
    title = str(best.get("title") or rec.get("title") or option_id)
    parts = best.get("parts") or []
    value = best.get("value")
    value_txt = f"{float(value):+.1f}" if value is not None else "?"
    if parts:
        summary = _parts_summary(parts, lang)
        reason = _t("plan.reason.choice_parts", lang, parts=summary, value=value_txt)
    elif value is not None and abs(float(value)) > _EPS:
        reason = _t("plan.reason.choice_value", lang, value=value_txt)
    elif rec.get("reasons"):
        reason = str(rec["reasons"][0])
    else:
        reason = _t("plan.reason.choice_default", lang)
    delta = float(value) / 100.0 if (value is not None and parts) else None
    return [
        _step(
            "event",
            "choice",
            _t("plan.step.choose", lang, title=title),
            reason,
            delta=delta,
            targets=[
                _target(
                    "choice",
                    title=title,
                    template_id=option_id or rec.get("template_id"),
                    instance_id=None,
                )
            ],
        )
    ]


def _path_plan(
    snap: SimpleNamespace,
    gamedata: Any,
    recs: dict[str, Any],
    *,
    lang: str | None,
) -> list[dict[str, Any]]:
    recs_enc = recs.get("encounter_recommendations") or []
    rec = recs_enc[0] if recs_enc else None
    if rec is None:
        return []
    title = str(rec.get("title") or rec.get("template_id") or "")
    if not title:
        return []
    reasons = [str(r) for r in (rec.get("reasons") or []) if r]
    reason = reasons[0] if reasons else _t("plan.reason.encounter", lang)
    delta = None
    cv_data = rec.get("choice_value") or {}
    if isinstance(cv_data, dict) and cv_data.get("parts") and cv_data.get("value") is not None:
        delta = float(cv_data["value"]) / 100.0
    return [
        _step(
            "path",
            "choice",
            _t("plan.step.choose", lang, title=title),
            reason,
            delta=delta,
            targets=[
                _target(
                    "choice",
                    title=title,
                    template_id=rec.get("template_id"),
                    instance_id=None,
                )
            ],
        )
    ]


def _pedestal_plan(snap: SimpleNamespace, recs: dict[str, Any], *, lang: str | None) -> list[dict[str, Any]]:
    advice = recs.get("upgrade_advice") or {}
    if not advice.get("active") or not advice.get("recommendations"):
        return []
    top = advice["recommendations"][0]
    title = str(top.get("title") or top.get("template_id") or "")
    if not title:
        return []
    mode = str(advice.get("mode") or "upgrade")
    if mode == "transform":
        text = _t("plan.step.transform", lang, item=title)
    else:
        text = _t("plan.step.upgrade", lang, item=title, tier=top.get("next_tier") or "?")
    reasons = [str(r) for r in (top.get("reasons") or []) if r]
    reason = reasons[0] if reasons else _t("plan.reason.upgrade", lang)
    iid = top.get("instance_id")
    return [
        _step(
            "pedestal",
            "upgrade",
            text,
            reason,
            targets=[
                _target(
                    "item",
                    title=title,
                    template_id=top.get("template_id"),
                    instance_id=iid,
                    slot=_item_slot(snap, iid),
                )
            ],
            positions=_board_item_positions(snap, iid, top.get("template_id")),
        )
    ]


# ---------------------------------------------------------------------------
# Publieke API
# ---------------------------------------------------------------------------


def build_plan(
    state: Any,
    gamedata: Any,
    recs: dict[str, Any] | None = None,
    *,
    shop: dict[str, Any] | None = None,
    choice: Any = None,
    enchantment: str | None = None,
    lang: str | None = None,
) -> list[dict[str, Any]]:
    """Genummerd stappenplan (lijst stappen) voor het huidige scherm."""
    recs = recs or {}
    snap = _snapshot(state)
    screen = detect_screen(snap, gamedata, recs)
    if screen == "shop":
        steps = _shop_plan(
            snap, gamedata, recs, shop=shop, enchantment=enchantment, lang=lang
        )
    elif screen == "event":
        steps = _event_plan(snap, gamedata, recs, choice=choice, lang=lang)
    elif screen == "path":
        steps = _path_plan(snap, gamedata, recs, lang=lang)
    elif screen == "pedestal":
        steps = _pedestal_plan(snap, recs, lang=lang)
    else:
        steps = []
    return _finalize(steps)


__all__ = ["build_plan", "detect_screen"]
