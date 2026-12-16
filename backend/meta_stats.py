"""Meta-statistieken van bazaardb.gg (``meta-stats.json``), lokaal geïmporteerd (HOME-245).

De app haalt dit bestand bewust niet zelf op (Cloudflare, kortlevend token): de gebruiker
exporteert de JSON via de browser en importeert hem hier. Alle kaart-ID's in het bestand zijn
dezelfde GUID's als ``cards.Id`` in ``GameData.db``; heldnamen zijn die van ``GameData``.

``MetaStatsStore`` bouwt bij het laden compacte opzoek-indexen en houdt de ruwe JSON niet vast.
Een ontbrekend of ongeldig bestand geeft een lege store (``loaded == False``), nooit een fout.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import META_STATS_FILE

logger = logging.getLogger(__name__)

COMMON_HERO = "Common"
ALL_HERO = "*"


class MetaStatsError(ValueError):
    """Het aangeboden meta-stats-bestand is niet bruikbaar."""


def _rate(part: Any, whole: Any) -> float | None:
    try:
        whole_f = float(whole)
        return float(part) / whole_f if whole_f > 0 else None
    except (TypeError, ValueError):
        return None


def _validate(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise MetaStatsError("meta-stats moet een JSON-object zijn")
    if not data.get("updatedAt"):
        raise MetaStatsError("veld 'updatedAt' ontbreekt")
    details = data.get("heroDetails")
    if not isinstance(details, dict) or not isinstance(details.get("cardStats"), list):
        raise MetaStatsError("veld 'heroDetails.cardStats' ontbreekt")
    return data


class _Index:
    """Onveranderlijke set opzoektabellen; wordt in één keer vervangen bij (her)laden."""

    def __init__(self, data: dict[str, Any], fingerprint: str) -> None:
        self.fingerprint = fingerprint
        self.updated_at: str = str(data.get("updatedAt") or "")
        self.total_runs: int = int(data.get("totalRuns") or 0)
        self.avg_wins: float = float(data.get("avgWins") or 0.0)
        details = data.get("heroDetails") or {}

        self.hero_wins: dict[str, float] = {}
        for h in data.get("heroes") or []:
            if h.get("hero") and h.get("wins_avg") is not None:
                self.hero_wins[h["hero"]] = float(h["wins_avg"])

        # (hero, id) -> {runs, wins_avg, ten_win_rate, perfect_rate}
        self.cards: dict[tuple[str, str], dict[str, Any]] = {}
        for c in details.get("cardStats") or []:
            runs = int(c.get("runs") or 0)
            self.cards[(c["hero"], c["cardId"])] = {
                "runs": runs,
                "wins_avg": float(c.get("winsAvg") or 0.0),
                "ten_win_rate": _rate(c.get("tenWin"), runs),
                "perfect_rate": _rate(c.get("perfect"), runs),
            }
        # aanvullend: per-held clusters (zonder 10-win-cijfers); alleen als cardStats de kaart mist
        for key in ("heroItemClusters", "heroSkillClusters"):
            for cl in data.get(key) or []:
                for s in cl.get("itemStats") or []:
                    self.cards.setdefault(
                        (cl["hero"], s["card_id"]),
                        {
                            "runs": int(s.get("run_count") or 0),
                            "wins_avg": float(s.get("wins_avg") or 0.0),
                            "ten_win_rate": None,
                            "perfect_rate": None,
                        },
                    )
        # globaal (alle helden)
        self.global_cards: dict[str, dict[str, Any]] = {}
        for key in ("items", "skills"):
            for s in data.get(key) or []:
                self.global_cards[s["card_id"]] = {
                    "runs": int(s.get("run_count") or 0),
                    "wins_avg": float(s.get("wins_avg") or 0.0),
                    "ten_win_rate": None,
                    "perfect_rate": None,
                }

        self.day_cards: dict[tuple[str, str, int], tuple[int, int]] = {}
        for c in details.get("dayCards") or []:
            self.day_cards[(c["hero"], c["cardId"], int(c["day"]))] = (
                int(c.get("wins") or 0),
                int(c.get("boards") or 0),
            )

        self.pairs: dict[tuple[str, frozenset[str]], dict[str, Any]] = {}
        for p in details.get("cardPairs") or []:
            boards = int(p.get("boards") or 0)
            self.pairs[(p["hero"], frozenset((p["cardA"], p["cardB"])))] = {
                "boards": boards,
                "winrate": _rate(p.get("wins"), boards),
                "adjacent_share": _rate(p.get("adjacent"), boards),
            }

        self.archetypes: dict[str, list[dict[str, Any]]] = {}
        for a in data.get("heroArchetypes") or []:
            hero = a.get("hero")
            lst = self.archetypes.setdefault(hero, [])
            lst.append(
                {
                    "key": f"{hero}:{len(lst)}",
                    "core": [str(i) for i in a.get("items") or []],
                    "supporting": [s["card_id"] for s in a.get("supportingItems") or []],
                    "top_skills": [s["card_id"] for s in a.get("topSkills") or []],
                    "count": int(a.get("count") or 0),
                    "ten_win_rate": None,
                    "wins_avg": float(a.get("wins_avg") or 0.0),
                    "axes": {},
                }
            )
        for pool in data.get("itemPools") or []:
            members = sorted(pool.get("members") or [], key=lambda m: -int(m.get("n") or 0))
            count = int(pool.get("count") or 0)
            self.archetypes.setdefault(pool.get("hero"), []).append(
                {
                    "key": str(pool.get("key")),
                    "core": [m["tid"] for m in members[:6]],
                    "supporting": [m["tid"] for m in members[6:]],
                    "top_skills": [],
                    "count": count,
                    "ten_win_rate": _rate(pool.get("tenWin"), count),
                    "wins_avg": float(pool.get("winsAvg") or 0.0),
                    "axes": dict(pool.get("axes") or {}),
                }
            )

        # (hero, tid, day) -> node; ook via de 'members' van een node
        self.nodes: dict[tuple[str, str, int], dict[str, Any]] = {}
        for r in (data.get("nodeSummary") or {}).get("rows") or []:
            node = {
                "type": r.get("type"),
                "pick_pct": r.get("pickPct"),
                "offer_pct": r.get("offerPct"),
                "wins_rest": r.get("winsRest"),
                "n_seen": r.get("nSeen"),
                "n_picked": r.get("nPicked"),
                "pick_by_skill": r.get("pickBySkill") or {},
            }
            for tid in {r.get("tid"), *(r.get("members") or [])}:
                if tid:
                    self.nodes.setdefault((r["hero"], tid, int(r["day"])), node)

        self.opponents: dict[tuple[str, str, int], dict[str, Any]] = {}
        for o in (data.get("dayPanels") or {}).get("opponents") or []:
            n = int(o.get("n") or 0)
            self.opponents[(o["hero"], o["opp"], int(o["day"]))] = {
                "n": n,
                "winrate": _rate(o.get("w"), n),
            }

    def baseline(self, hero: str) -> float:
        return self.hero_wins.get(hero, self.avg_wins)


class MetaStatsStore:
    """Laadt, valideert en indexeert ``data/meta_stats.json``."""

    def __init__(self, path: Path = META_STATS_FILE) -> None:
        self.path = Path(path)
        self._idx: _Index | None = None
        self._lock = threading.Lock()

    # -- laden / importeren -------------------------------------------------
    def load(self) -> bool:
        """Leest het bestand; ontbreekt of ongeldig → lege store (geen exceptie)."""
        try:
            raw = self.path.read_bytes()
            self._idx = self._build(raw)
            return True
        except FileNotFoundError:
            self._idx = None
        except Exception as exc:  # noqa: BLE001 - kapot bestand mag de app niet stoppen
            logger.warning("Kon meta-stats niet laden: %s", exc)
            self._idx = None
        return False

    @staticmethod
    def _build(raw: bytes) -> _Index:
        try:
            data = _validate(json.loads(raw))
        except json.JSONDecodeError as exc:
            raise MetaStatsError(f"ongeldige JSON: {exc}") from exc
        return _Index(data, hashlib.sha1(raw).hexdigest()[:12])

    def import_json(self, raw: bytes | str | dict[str, Any]) -> dict[str, Any]:
        """Valideert, schrijft atomisch naar het databestand en herindexeert; geeft ``info()``."""
        if isinstance(raw, dict):
            raw = json.dumps(raw, ensure_ascii=False).encode("utf-8")
        elif isinstance(raw, str):
            raw = raw.encode("utf-8")
        idx = self._build(bytes(raw))  # gooit MetaStatsError bij ongeldige invoer
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_bytes(bytes(raw))
            os.replace(tmp, self.path)
            self._idx = idx
        return self.info()

    # -- status ---------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self._idx is not None

    @property
    def fingerprint(self) -> str:
        """Verandert na elke import met andere inhoud; leeg zolang er niets geladen is."""
        idx = self._idx
        return f"{idx.updated_at}|{idx.fingerprint}" if idx else ""

    def info(self) -> dict[str, Any]:
        idx = self._idx
        if idx is None:
            return {"loaded": False, "updated_at": None, "total_runs": 0, "age_hours": None}
        age: float | None = None
        try:
            dt = datetime.fromisoformat(idx.updated_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age = round(max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0), 1)
        except ValueError:
            pass
        return {
            "loaded": True,
            "updated_at": idx.updated_at,
            "total_runs": idx.total_runs,
            "age_hours": age,
        }

    # -- opzoeken ----------------------------------------------------------------
    def card_stat(self, hero: str, card_id: str) -> dict[str, Any] | None:
        """``{runs, wins_avg, ten_win_rate, perfect_rate, delta}``; delta t.o.v. gem. wins van de held."""
        idx = self._idx
        if idx is None:
            return None
        stat = idx.cards.get((hero, card_id))
        if stat is not None:
            base = idx.baseline(hero)
        else:
            stat = idx.global_cards.get(card_id)
            base = idx.avg_wins
        if stat is None:
            return None
        return {**stat, "delta": round(stat["wins_avg"] - base, 3)}

    def card_day_winrate(self, hero: str, card_id: str, day: int) -> dict[str, Any] | None:
        idx = self._idx
        hit = idx.day_cards.get((hero, card_id, int(day))) if idx else None
        if not hit or hit[1] <= 0:
            return None
        return {"winrate": hit[0] / hit[1], "boards": hit[1]}

    def pair_stat(self, hero: str, a: str, b: str) -> dict[str, Any] | None:
        """``{boards, winrate, adjacent_share}``, onafhankelijk van de volgorde van a en b."""
        idx = self._idx
        return idx.pairs.get((hero, frozenset((a, b)))) if idx else None

    def archetypes(self, hero: str) -> list[dict[str, Any]]:
        idx = self._idx
        return list(idx.archetypes.get(hero, [])) if idx else []

    def node_stat(self, hero: str, node_id: str, day: int) -> dict[str, Any] | None:
        """Encounter-statistiek; valt terug op ``hero == '*'`` en daarna op dag 0 (totaal)."""
        idx = self._idx
        if idx is None:
            return None
        for h in (hero, ALL_HERO):
            for d in (int(day), 0):
                hit = idx.nodes.get((h, node_id, d))
                if hit is not None:
                    return hit
        return None

    def opponent_winrate(self, hero: str, opp_id: str, day: int) -> dict[str, Any] | None:
        """Winstkans van ``hero`` tegen tegenstander ``opp_id`` (heldnaam); valt terug op ``All``."""
        idx = self._idx
        if idx is None:
            return None
        for h in (hero, "All"):
            hit = idx.opponents.get((h, opp_id, int(day)))
            if hit is not None:
                return hit
        return None

    def card_meta(self, hero: str, card_id: str) -> dict[str, Any] | None:
        """Payload-contract voor de UI: ``{runs, wins_avg, delta, ten_win_rate}`` of ``None``."""
        s = self.card_stat(hero, card_id)
        if s is None:
            return None
        return {
            "runs": s["runs"],
            "wins_avg": s["wins_avg"],
            "delta": s["delta"],
            "ten_win_rate": s["ten_win_rate"],
        }
