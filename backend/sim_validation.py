"""Kalibratie van de gevechtssimulator tegen echte gevechten (HOME-211).

Echte gevechten (bord speler, bord tegenstander, uitkomst en waar beschikbaar
schade/duur) worden bewaard als runtime-artefact in ``data/combat_fights.json``.
Elk bewaard gevecht wordt gesimuleerd met ``combat_sim.from_combat_record`` voor
beide kanten en vaste seeds. Het rapport vergelijkt de voorspelde winstkans met
de uitkomst (Brier-score, buckets), duur en eind-HP, telt per item/skill hoe
vaak het voorkomt in gevechten met grote afwijking en somt de niet-ondersteunde
effecten per gevecht op.

Bronnen voor het verzamelen: de bestaande records van de draaiende backend
(``http://127.0.0.1:8765/api/combat-log``), JSON-exports daarvan en NDJSON-
capturebestanden van de memory-capture-worker (regels met ``kind: combat_sim``).
Een bron mag een bestand, een map (alle ``*.json``/``*.jsonl``/``*.ndjson``) of
een URL zijn.

CLI::

    python -m backend.sim_validation collect [--source SRC ...] [--store PATH]
    python -m backend.sim_validation report [--store PATH] [--runs N] [--json]

``combat_sim.py`` wordt niet gewijzigd: alleen de publieke API
(``from_combat_record``, ``simulate``, ``SimResult``) wordt gebruikt.
``SimResult`` geeft geen gesimuleerde schade vrij; schade wordt daarom aan de
echte kant vastgelegd en gerapporteerd, terwijl duur en eind-HP direct
vergeleken worden.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable

from . import combat_sim
from . import config

STORE_VERSION = 1
STORE_FILENAME = "combat_fights.json"
STORE_ENV = "BAZAAR_SIM_VALIDATION_FILE"
DEFAULT_API_URL = f"http://{config.HOST}:{config.PORT}/api/combat-log"

DEFAULT_RUNS = 200
BASE_SEED = 1
DEFAULT_TIME_BUDGET_MS: float | None = None
BIG_ERROR_THRESHOLD = 0.5
DEFAULT_TOP_N = 20
BUCKET_COUNT = 10

_TOTAL_KEYS = (
    "damage",
    "burn",
    "poison",
    "sandstorm",
    "heal",
    "regen",
    "shield",
    "joy",
    "shield_absorbed",
    "crits",
    "haste",
    "slow",
    "freeze",
    "rage",
    "uses",
    "total_damage",
    "total_heal",
    "dps",
)
_SKIP_REASONS = {
    "no_outcome": "geen uitkomst bekend",
    "no_player_items": "geen bekende speler-items",
    "no_opponent_items": "geen bekende tegenstander-items",
}
_CAPTURE_SUFFIXES = (".json", ".jsonl", ".ndjson")


# ---------------------------------------------------------------------------
# Normalisatie
# ---------------------------------------------------------------------------


def _to_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        try:
            num = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if num != num or num in (float("inf"), float("-inf")):  # NaN/inf
        return None
    return int(num) if num.is_integer() else num


def _to_int(value: Any) -> int | None:
    num = _to_number(value)
    return int(num) if num is not None else None


def _card_type(card: dict[str, Any]) -> str:
    raw = card.get("card_type") or card.get("type")
    if raw:
        text = str(raw).strip()
        if text.lower() == "skill":
            return "Skill"
        if text.lower() == "item":
            return "Item"
        if text:
            return text
    if str(card.get("instance_id") or "").startswith("skl_"):
        return "Skill"
    return "Item"


def _normalize_card(card: Any) -> dict[str, Any] | None:
    if not isinstance(card, dict):
        return None
    tid = str(card.get("template_id") or "").strip().lower()
    if not tid:
        return None
    tier = card.get("tier")
    enchantment = card.get("enchantment")
    return {
        "template_id": tid,
        "title": str(card.get("title") or "").strip(),
        "card_type": _card_type(card),
        "tier": "" if tier is None else str(tier).strip(),
        "enchantment": "" if enchantment is None else str(enchantment).strip(),
    }


def _normalize_cards(cards: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(cards, list):
        return out
    for card in cards:
        normalized = _normalize_card(card)
        if normalized is not None:
            out.append(normalized)
    return out


def _normalize_totals(raw: Any) -> dict[str, int | float]:
    out: dict[str, int | float] = {}
    if not isinstance(raw, dict):
        return out
    for key in _TOTAL_KEYS:
        num = _to_number(raw.get(key))
        if num is not None:
            out[key] = num
    if "total_damage" not in out:
        parts = [out.get(k) for k in ("damage", "burn", "poison", "sandstorm")]
        if any(p is not None for p in parts):
            out["total_damage"] = sum(p for p in parts if p is not None)
    if "total_heal" not in out and ("heal" in out or "regen" in out):
        out["total_heal"] = out.get("heal", 0) + out.get("regen", 0)
    return out


def _end_hp(raw: dict[str, Any], side: str) -> float | None:
    """Speler-/tegenstander-HP aan het eind van het gevecht (laatste timeline-punt)."""
    hp_key = "player_end_hp" if side == "player" else "opponent_end_hp"
    if hp_key in raw:
        value = _to_number(raw.get(hp_key))
        if value is not None:
            return value
    point_key = "p_hp" if side == "player" else "o_hp"
    timeline = raw.get("timeline")
    if not isinstance(timeline, list):
        return None
    for point in reversed(timeline):
        if isinstance(point, dict) and point.get(point_key) is not None:
            return _to_number(point.get(point_key))
    return None


def _fight_fingerprint(fight: dict[str, Any]) -> str:
    payload = {k: v for k, v in fight.items() if k not in ("id", "timestamp")}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.blake2b(blob.encode("utf-8"), digest_size=8).hexdigest()


def normalize_fight(raw: Any) -> dict[str, Any] | None:
    """Zet een ruw gevechtsrecord (combat_history, export of capture-frame) om naar de opslagvorm."""
    if not isinstance(raw, dict):
        return None
    if raw.get("_context_update"):
        return None
    if "won" in raw and raw.get("won") is not None:
        won: bool | None = bool(raw.get("won"))
    elif raw.get("winner"):
        won = str(raw.get("winner")).strip().lower() == "player"
    else:
        won = None
    winner = str(raw.get("winner") or "").strip()
    if not winner and won is not None:
        winner = "Player" if won else "Opponent"
    combat_type = str(raw.get("combat_type") or "").strip().upper()
    if combat_type not in ("PVE", "PVP"):
        combat_type = ""
    duration = _to_number(raw.get("duration_s"))
    record: dict[str, Any] = {
        "id": str(raw.get("id") or "").strip(),
        "day": _to_int(raw.get("day")) or 0,
        "hour": _to_int(raw.get("hour")),
        "combat_type": combat_type,
        "player_hero": str(raw.get("player_hero") or "").strip(),
        "opponent_name": str(raw.get("opponent_name") or raw.get("encounter_id") or "").strip(),
        "opponent_hero": str(raw.get("opponent_hero") or "").strip(),
        "won": won,
        "winner": winner,
        "duration_s": round(float(duration), 2) if duration and duration > 0 else None,
        "timestamp": str(raw.get("timestamp") or "").strip(),
        "player_health_max": _to_int(raw.get("player_health_max")),
        "opponent_health_max": _to_int(raw.get("opponent_health_max")),
        "player_totals": _normalize_totals(raw.get("player_totals")),
        "opponent_totals": _normalize_totals(raw.get("opponent_totals")),
        "player_end_hp": _end_hp(raw, "player"),
        "opponent_end_hp": _end_hp(raw, "opponent"),
        "player_cards": _normalize_cards(raw.get("player_cards")),
        "opponent_cards": _normalize_cards(raw.get("opponent_cards")),
    }
    if not record["id"]:
        record["id"] = "fp:" + _fight_fingerprint(record)
    return record


# ---------------------------------------------------------------------------
# Opslag (data/combat_fights.json, runtime-artefact)
# ---------------------------------------------------------------------------


def default_store_path() -> Path:
    override = os.environ.get(STORE_ENV, "").strip()
    if override:
        return Path(override)
    return config.DATA_DIR / STORE_FILENAME


def _store_path(path: str | Path | None) -> Path:
    return Path(path) if path else default_store_path()


def _extract_records(payload: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if isinstance(payload, list):
        records = [r for r in payload if isinstance(r, dict)]
    elif isinstance(payload, dict):
        if isinstance(payload.get("history"), list):
            records = [r for r in payload["history"] if isinstance(r, dict)]
        elif isinstance(payload.get("fights"), list):
            records = [r for r in payload["fights"] if isinstance(r, dict)]
        elif payload.get("kind") == "combat_sim" and isinstance(payload.get("data"), dict):
            records = [payload["data"]]
        elif any(k in payload for k in ("player_cards", "opponent_cards", "card_stats")):
            records = [payload]
    return [r for r in records if not r.get("_context_update")]


def _records_from_lines(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        records.extend(_extract_records(obj))
    return records


def _read_file_records(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    if path.suffix.lower() in (".jsonl", ".ndjson"):
        return _records_from_lines(text)
    try:
        payload = json.loads(text)
    except ValueError:
        return _records_from_lines(text)
    return _extract_records(payload)


def read_source(source: str | Path) -> list[dict[str, Any]]:
    """Lees ruwe gevechtsrecords uit een URL, JSON/NDJSON-bestand of map."""
    src = str(source)
    if src.startswith(("http://", "https://")):
        with urllib.request.urlopen(src, timeout=10) as resp:  # noqa: S310 - lokale backend
            payload = json.loads(resp.read().decode("utf-8"))
        return _extract_records(payload)
    path = Path(src)
    if path.is_dir():
        records: list[dict[str, Any]] = []
        for child in sorted(path.iterdir(), key=lambda p: p.name):
            if child.is_file() and child.suffix.lower() in _CAPTURE_SUFFIXES:
                records.extend(_read_file_records(child))
        return records
    if not path.exists():
        raise FileNotFoundError(f"bron niet gevonden: {path}")
    return _read_file_records(path)


def load_fights(path: str | Path | None = None) -> list[dict[str, Any]]:
    store = _store_path(path)
    if not store.exists():
        return []
    try:
        payload = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return _extract_records(payload)


def save_fights(fights: Iterable[dict[str, Any]], path: str | Path | None = None) -> Path:
    store = _store_path(path)
    store.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": STORE_VERSION, "fights": list(fights)}
    tmp = store.with_suffix(store.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(store)
    return store


def merge_fights(
    existing: Iterable[dict[str, Any]], incoming: Iterable[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int, int]:
    """Dedupliceer op ``id``; geeft (samengevoegde lijst, nieuw, bijgewerkt)."""
    merged = [dict(f) for f in existing if isinstance(f, dict)]
    index: dict[str, int] = {}
    for i, fight in enumerate(merged):
        fid = str(fight.get("id") or "")
        if fid and fid not in index:
            index[fid] = i
    added = updated = 0
    for fight in incoming:
        if not isinstance(fight, dict):
            continue
        fid = str(fight.get("id") or "")
        if not fid:
            continue
        if fid not in index:
            index[fid] = len(merged)
            merged.append(dict(fight))
            added += 1
        elif merged[index[fid]] != fight:
            merged[index[fid]] = dict(fight)
            updated += 1
    return merged, added, updated


def collect_sources(
    sources: Iterable[str | Path] | None = None, store_path: str | Path | None = None
) -> dict[str, Any]:
    """Verzamel gevechten uit bronnen en voeg ze toe aan de opslag in ``data/``."""
    srcs = [str(s) for s in (sources if sources is not None else [DEFAULT_API_URL])]
    existing = load_fights(store_path)
    incoming: list[dict[str, Any]] = []
    for src in srcs:
        for raw in read_source(src):
            record = normalize_fight(raw)
            if record is not None:
                incoming.append(record)
    merged, added, updated = merge_fights(existing, incoming)
    store = _store_path(store_path)
    if added or updated or not store.exists():
        save_fights(merged, store_path)
    return {
        "sources": srcs,
        "incoming": len(incoming),
        "added": added,
        "updated": updated,
        "unchanged": len(incoming) - added - updated,
        "total": len(merged),
        "path": str(store),
    }


# ---------------------------------------------------------------------------
# Validatie / rapport
# ---------------------------------------------------------------------------


def _bucket_index(win_chance: float) -> int:
    idx = int(win_chance * BUCKET_COUNT)
    if win_chance >= 1.0:
        idx = BUCKET_COUNT - 1
    return max(0, min(BUCKET_COUNT - 1, idx))


def _safe_mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _round_or_none(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _total_damage(totals: dict[str, Any]) -> int | float | None:
    if not totals:
        return None
    if totals.get("total_damage") is not None:
        return totals.get("total_damage")
    parts = [totals.get(k) for k in ("damage", "burn", "poison", "sandstorm")]
    parts = [p for p in parts if isinstance(p, (int, float))]
    return sum(parts) if parts else None


def validate_fights(
    fights: Iterable[dict[str, Any]],
    gamedata: Any,
    *,
    runs: int = DEFAULT_RUNS,
    seed: int = BASE_SEED,
    threshold: float = BIG_ERROR_THRESHOLD,
    time_budget_ms: float | None = DEFAULT_TIME_BUDGET_MS,
    top_n: int | None = DEFAULT_TOP_N,
) -> dict[str, Any]:
    """Simuleer elk bewaard gevecht en bouw het kalibratierapport op."""
    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in fights:
        record = normalize_fight(raw)
        if record is None:
            continue
        if record["id"] in seen_ids:
            continue
        seen_ids.add(record["id"])
        records.append(record)

    rows: list[dict[str, Any]] = []
    row_fights: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for record in records:
        if record.get("won") is None:
            skipped.append({"id": record["id"], "reason": "no_outcome"})
            continue
        player = combat_sim.from_combat_record(record, gamedata, "player")
        opponent = combat_sim.from_combat_record(record, gamedata, "opponent")
        if not player.items:
            skipped.append({"id": record["id"], "reason": "no_player_items"})
            continue
        if not opponent.items:
            skipped.append({"id": record["id"], "reason": "no_opponent_items"})
            continue
        res = combat_sim.simulate(
            player, opponent, runs=runs, seed=seed, time_budget_ms=time_budget_ms
        )
        won = bool(record["won"])
        actual = 1.0 if won else 0.0
        win_chance = round(res.win_rate, 4)
        error = round(win_chance - actual, 4)
        abs_error = round(abs(win_chance - actual), 4)
        big_error = abs(win_chance - actual) >= threshold
        duration_real = record.get("duration_s")
        hp_left_real = record.get("player_end_hp")
        rows.append(
            {
                "id": record["id"],
                "day": record.get("day") or 0,
                "combat_type": record.get("combat_type") or "",
                "player_hero": record.get("player_hero") or "",
                "opponent": record.get("opponent_name") or "Tegenstander",
                "won": won,
                "win_chance": win_chance,
                "ci_low": round(res.ci_low, 4),
                "ci_high": round(res.ci_high, 4),
                "error": error,
                "abs_error": abs_error,
                "big_error": big_error,
                "brier": round((win_chance - actual) ** 2, 4),
                "duration_real_s": duration_real,
                "duration_sim_s": round(res.avg_duration, 2),
                "duration_diff_s": (
                    round(res.avg_duration - float(duration_real), 2)
                    if duration_real is not None
                    else None
                ),
                "hp_left_real": hp_left_real,
                "hp_left_sim": round(res.avg_hp_left, 1),
                "player_total_damage": _total_damage(record.get("player_totals") or {}),
                "opponent_total_damage": _total_damage(record.get("opponent_totals") or {}),
                "runs": res.runs,
                "deterministic": res.deterministic,
                "unsupported_effects": dict(res.unsupported_effects),
                "unsupported_count": len(res.unsupported_effects),
            }
        )
        row_fights.append(record)

    # -- kalibratie -------------------------------------------------------
    preds = [r["win_chance"] for r in rows]
    acts = [1.0 if r["won"] else 0.0 for r in rows]
    eps = 1e-3
    log_losses = []
    for p, a in zip(preds, acts):
        pc = min(1.0 - eps, max(eps, p))
        log_losses.append(-(a * math.log(pc) + (1.0 - a) * math.log(1.0 - pc)))
    calibration = {
        "brier": _round_or_none(_safe_mean([(p - a) ** 2 for p, a in zip(preds, acts)]), 4),
        "accuracy": _round_or_none(
            _safe_mean([1.0 if (p >= 0.5) == bool(r["won"]) else 0.0 for p, r in zip(preds, rows)]), 4
        ),
        "log_loss": _round_or_none(_safe_mean(log_losses), 4),
        "mean_abs_error": _round_or_none(_safe_mean([abs(p - a) for p, a in zip(preds, acts)]), 4),
        "wins": sum(1 for r in rows if r["won"]),
        "losses": sum(1 for r in rows if not r["won"]),
    }

    buckets: list[dict[str, Any]] = []
    for i in range(BUCKET_COUNT):
        low = i / BUCKET_COUNT
        high = (i + 1) / BUCKET_COUNT
        members = [
            (r, p) for r, p in zip(rows, preds) if _bucket_index(p) == i
        ]
        buckets.append(
            {
                "low": round(low, 2),
                "high": round(high, 2),
                "label": f"{int(round(low * 100))}-{int(round(high * 100))}%",
                "count": len(members),
                "avg_predicted": _round_or_none(_safe_mean([p for _, p in members]), 4),
                "actual_win_rate": _round_or_none(
                    _safe_mean([1.0 if r["won"] else 0.0 for r, _ in members]), 4
                ),
            }
        )

    # -- duur / eind-HP / schade -----------------------------------------
    dur_pairs = [
        (float(r["duration_real_s"]), float(r["duration_sim_s"]))
        for r in rows
        if r["duration_real_s"] is not None and float(r["duration_real_s"]) > 0
    ]
    duration_stats = {
        "count": len(dur_pairs),
        "mean_real_s": _round_or_none(_safe_mean([a for a, _ in dur_pairs]), 2),
        "mean_sim_s": _round_or_none(_safe_mean([b for _, b in dur_pairs]), 2),
        "mean_abs_diff_s": _round_or_none(_safe_mean([abs(b - a) for a, b in dur_pairs]), 2),
    }
    hp_pairs = [
        (float(r["hp_left_real"]), float(r["hp_left_sim"]))
        for r in rows
        if r["hp_left_real"] is not None
    ]
    hp_stats = {
        "count": len(hp_pairs),
        "mean_real": _round_or_none(_safe_mean([a for a, _ in hp_pairs]), 1),
        "mean_sim": _round_or_none(_safe_mean([b for _, b in hp_pairs]), 1),
        "mean_abs_diff": _round_or_none(_safe_mean([abs(b - a) for a, b in hp_pairs]), 1),
    }
    player_damage = [float(r["player_total_damage"]) for r in rows if r["player_total_damage"] is not None]
    opponent_damage = [
        float(r["opponent_total_damage"]) for r in rows if r["opponent_total_damage"] is not None
    ]
    damage_stats = {
        "count": len(player_damage),
        "mean_player_total_damage": _round_or_none(_safe_mean(player_damage), 1),
        "mean_opponent_total_damage": _round_or_none(_safe_mean(opponent_damage), 1),
    }

    # -- items/skills in gevechten met grote afwijking ---------------------
    card_agg: dict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
    for row, record in zip(rows, row_fights):
        for side in ("player", "opponent"):
            seen_cards: set[tuple[str, str, str]] = set()
            for card in record.get(f"{side}_cards") or []:
                tid = card.get("template_id") or ""
                if not tid:
                    continue
                ctype = card.get("card_type") or "Item"
                key = (side, ctype, tid)
                if key in seen_cards:
                    continue
                seen_cards.add(key)
                entry = card_agg.get(key)
                if entry is None:
                    entry = {
                        "template_id": tid,
                        "title": card.get("title") or "",
                        "card_type": ctype,
                        "side": side,
                        "fights": 0,
                        "big_error_fights": 0,
                        "_abs_error_sum": 0.0,
                    }
                    card_agg[key] = entry
                if not entry["title"] and card.get("title"):
                    entry["title"] = card["title"]
                entry["fights"] += 1
                entry["_abs_error_sum"] += row["abs_error"]
                if row["big_error"]:
                    entry["big_error_fights"] += 1
    cards_out: list[dict[str, Any]] = []
    for entry in card_agg.values():
        fights_n = max(1, entry["fights"])
        cards_out.append(
            {
                "template_id": entry["template_id"],
                "title": entry["title"],
                "card_type": entry["card_type"],
                "side": entry["side"],
                "fights": entry["fights"],
                "big_error_fights": entry["big_error_fights"],
                "big_error_rate": round(entry["big_error_fights"] / fights_n, 3),
                "mean_abs_error": round(entry["_abs_error_sum"] / fights_n, 3),
            }
        )
    cards_out.sort(
        key=lambda e: (
            -e["big_error_fights"],
            -e["big_error_rate"],
            -e["fights"],
            e["template_id"],
        )
    )
    if top_n is not None:
        cards_out = cards_out[: max(0, int(top_n))]

    # -- niet-ondersteunde effecten --------------------------------------
    unsupported_agg: dict[str, dict[str, int]] = {}
    fights_with_unsupported = 0
    for row in rows:
        effects = row["unsupported_effects"]
        if effects:
            fights_with_unsupported += 1
        for key, count in effects.items():
            entry = unsupported_agg.setdefault(key, {"fights": 0, "count": 0})
            entry["fights"] += 1
            entry["count"] += int(count)
    unsupported_effects = [
        {"effect": key, "fights": val["fights"], "count": val["count"]}
        for key, val in unsupported_agg.items()
    ]
    unsupported_effects.sort(key=lambda e: (-e["fights"], -e["count"], e["effect"]))
    if top_n is not None:
        unsupported_effects = unsupported_effects[: max(0, int(top_n))]

    return {
        "stored": len(records),
        "validated": len(rows),
        "skipped": skipped,
        "threshold": threshold,
        "seed": seed,
        "runs": runs,
        "calibration": calibration,
        "buckets": buckets,
        "duration": duration_stats,
        "hp_left": hp_stats,
        "damage": damage_stats,
        "cards": cards_out,
        "unsupported": {
            "fights_with_unsupported": fights_with_unsupported,
            "effects": unsupported_effects,
        },
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# Tekstuele weergave
# ---------------------------------------------------------------------------


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def _num(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return f"{float(value):.{digits}f}"


def _oneline(text: Any) -> str:
    return " ".join(str(text or "").split())


def report_text(report: dict[str, Any], *, show_rows: bool = True) -> str:
    """Nederlandstalige samenvatting van het rapport voor de terminal."""
    lines: list[str] = []
    lines.append(
        f"Gevechten in opslag: {report['stored']} | gesimuleerd: {report['validated']} | "
        f"overgeslagen: {len(report['skipped'])}"
    )
    cal = report["calibration"]
    lines.append(
        "Kalibratie: "
        f"Brier {_num(cal['brier'], 3)} | nauwkeurigheid {_pct(cal['accuracy'])} | "
        f"log-loss {_num(cal['log_loss'], 3)} | gem. |fout| {_num(cal['mean_abs_error'], 3)} | "
        f"{cal['wins']} gewonnen / {cal['losses']} verloren"
    )
    if report["validated"]:
        lines.append("Kansbucket     n   voorspeld  werkelijk")
        for b in report["buckets"]:
            if not b["count"]:
                continue
            lines.append(
                f"  {b['label']:<10} {b['count']:>3}   {_pct(b['avg_predicted']):>7}    {_pct(b['actual_win_rate']):>7}"
            )
    dur = report["duration"]
    if dur["count"]:
        lines.append(
            f"Duur (n={dur['count']}): echt gem. {_num(dur['mean_real_s'], 1)}s | "
            f"gesimuleerd gem. {_num(dur['mean_sim_s'], 1)}s | gem. |verschil| {_num(dur['mean_abs_diff_s'], 1)}s"
        )
    hp = report["hp_left"]
    if hp["count"]:
        lines.append(
            f"Eind-HP speler (n={hp['count']}): echt gem. {_num(hp['mean_real'], 1)} | "
            f"gesimuleerd gem. {_num(hp['mean_sim'], 1)} | gem. |verschil| {_num(hp['mean_abs_diff'], 1)}"
        )
    dmg = report["damage"]
    if dmg["count"]:
        lines.append(
            f"Schade echt (n={dmg['count']}): speler gem. {_num(dmg['mean_player_total_damage'], 1)} | "
            f"tegenstander gem. {_num(dmg['mean_opponent_total_damage'], 1)}"
        )

    if show_rows and report["rows"]:
        lines.append("")
        lines.append("Per gevecht:")
        for r in report["rows"]:
            mark = " (!)" if r["big_error"] else ""
            lines.append(
                f"  dag {r['day']:>2} {r['combat_type'] or '?':<3} "
                f"{'W' if r['won'] else 'V'} vs {_oneline(r['opponent'])[:28]:<28} "
                f"voorspeld {_pct(r['win_chance']):>4} "
                f"(CI {_pct(r['ci_low'])}-{_pct(r['ci_high'])}) "
                f"duur {_num(r['duration_real_s'], 1)}s/{_num(r['duration_sim_s'], 1)}s "
                f"niet-ondersteund {r['unsupported_count']}{mark}"
            )

    if report["validated"]:
        lines.append("")
        big_cards = [c for c in report["cards"] if c["big_error_fights"] > 0]
        lines.append(
            f"Items/skills in gevechten met grote afwijking "
            f"(|voorspeld - uitkomst| >= {report['threshold']:.2f}):"
        )
        if big_cards:
            for c in big_cards:
                label = _oneline(c["title"]) or c["template_id"]
                lines.append(
                    f"  {c['side']:<8} {c['card_type']:<5} {label[:28]:<28} ({c['template_id']})  "
                    f"{c['big_error_fights']}/{c['fights']} groot ({_pct(c['big_error_rate'])})  "
                    f"gem. |fout| {_num(c['mean_abs_error'], 2)}"
                )
        else:
            lines.append("  geen")

    unsup = report["unsupported"]
    if unsup["effects"]:
        lines.append("")
        lines.append(
            f"Niet-ondersteunde effecten (in {unsup['fights_with_unsupported']} van "
            f"{report['validated']} gevechten):"
        )
        for e in unsup["effects"]:
            lines.append(f"  {e['fights']}x gevecht / {e['count']}x totaal  {_oneline(e['effect'])}")

    if report["skipped"]:
        lines.append("")
        lines.append("Overgeslagen:")
        for s in report["skipped"]:
            reason = _SKIP_REASONS.get(s["reason"], s["reason"])
            lines.append(f"  {s['id']}: {reason}")

    if not report["validated"]:
        lines.append("")
        lines.append("Geen gevechten om te simuleren. Verzamel eerst gevechten met 'collect'.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.sim_validation",
        description="Kalibratie van de gevechtssimulator tegen echte gevechten.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser(
        "collect", help="Verzamel gevechten uit bestaande records/bestanden naar data/."
    )
    p_collect.add_argument(
        "--source",
        action="append",
        default=None,
        help=f"URL, JSON/NDJSON-bestand of map (herhaalbaar; standaard {DEFAULT_API_URL}).",
    )
    p_collect.add_argument("--store", default=None, help="Pad van het opslagbestand.")
    p_collect.add_argument("--json", action="store_true", help="JSON-uitvoer.")

    p_report = sub.add_parser("report", help="Simuleer alle bewaarde gevechten en maak het rapport.")
    p_report.add_argument("--store", default=None, help="Pad van het opslagbestand.")
    p_report.add_argument("--runs", type=int, default=DEFAULT_RUNS, help="Max. runs per gevecht.")
    p_report.add_argument("--seed", type=int, default=BASE_SEED, help="Vaste seed per gevecht.")
    p_report.add_argument(
        "--threshold",
        type=float,
        default=BIG_ERROR_THRESHOLD,
        help="Drempel voor 'grote afwijking' (|voorspeld - uitkomst|).",
    )
    p_report.add_argument(
        "--time-budget-ms",
        type=float,
        default=None,
        help="Max. simulatietijd per gevecht in ms (standaard onbeperkt voor reproduceerbaarheid).",
    )
    p_report.add_argument(
        "--top", type=int, default=DEFAULT_TOP_N, help="Max. aantal items/skills en effecten in het rapport."
    )
    p_report.add_argument("--json", action="store_true", help="Rapport als JSON.")
    p_report.add_argument("--no-rows", action="store_true", help="Geen regels per gevecht tonen.")
    return parser


def _cmd_collect(args: argparse.Namespace) -> int:
    sources = args.source or [DEFAULT_API_URL]
    try:
        result = collect_sources(sources, args.store)
    except (OSError, ValueError) as exc:
        print(f"Fout bij verzamelen: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"Bronnen: {', '.join(result['sources'])}\n"
            f"Gelezen: {result['incoming']} | nieuw: {result['added']} | "
            f"bijgewerkt: {result['updated']} | ongewijzigd: {result['unchanged']} | "
            f"totaal in opslag: {result['total']} ({result['path']})"
        )
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    from .gamedata import GameData

    if not config.GAME_DATA_DB.exists():
        print(f"GameData.db niet gevonden: {config.GAME_DATA_DB}", file=sys.stderr)
        return 1
    gamedata = GameData(config.GAME_DATA_DB)
    fights = load_fights(args.store)
    report = validate_fights(
        fights,
        gamedata,
        runs=args.runs,
        seed=args.seed,
        threshold=args.threshold,
        time_budget_ms=args.time_budget_ms,
        top_n=args.top,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(report_text(report, show_rows=not args.no_rows))
    return 0


def _main(argv: list[str] | None = None) -> int:
    try:  # Windows-console (cp1252) mag niet crashen op een vreemd teken in gevechtsdata
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "collect":
        return _cmd_collect(args)
    if args.command == "report":
        return _cmd_report(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(_main())
