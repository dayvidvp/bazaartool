"""Offline visual shop card matcher using official Unity RGB artwork fingerprints."""

from __future__ import annotations

import base64
import gzip
import json
import logging
import math
import threading
import time
from dataclasses import dataclass
from operator import mul, sub
from pathlib import Path
from typing import Any

from PIL import Image

from .gamedata import GameData
from .icon_extractor import HERO_TO_BUNDLE, IconExtractor

logger = logging.getLogger(__name__)


INNER_X1, INNER_Y1, INNER_X2, INNER_Y2 = 0.07, 0.09, 0.93, 0.90


def _crop_inner_art(im: Image.Image) -> Image.Image:
    """Crop inner card artwork (excluding metal frames and corner/top badges)."""
    tw, th = im.size
    x1 = int(tw * INNER_X1)
    y1 = int(th * INNER_Y1)
    x2 = max(x1 + 8, int(tw * INNER_X2))
    y2 = max(y1 + 8, int(th * INNER_Y2))
    return im.crop((x1, y1, x2, y2))


def _crop_skill_inner(im: Image.Image) -> Image.Image:
    """Crop central circular-safe 20%..80% region of a skill medallion."""
    tw, th = im.size
    x1 = int(tw * 0.20)
    y1 = int(th * 0.20)
    x2 = max(x1 + 8, int(tw * 0.80))
    y2 = max(y1 + 8, int(th * 0.80))
    return im.crop((x1, y1, x2, y2))


def _to_unit_vec_f(vals: list[float] | bytes) -> list[float]:
    n = len(vals)
    if n == 0:
        return []
    mean = sum(vals) / n
    centered = [v - mean for v in vals]
    norm = math.sqrt(sum(v * v for v in centered)) or 1.0
    inv = 1.0 / norm
    return [v * inv for v in centered]


def _to_unit_vec(raw_bytes: bytes) -> list[float]:
    return _to_unit_vec_f(raw_bytes)


def _to_zrgb_unit_vec(raw_bytes: bytes) -> list[float]:
    """Per-channel zero-mean variance-normalized RGB vector (invariant to color tints)."""
    n = len(raw_bytes)
    if n < 3:
        return []
    ch_norm: list[list[float]] = [
        _to_unit_vec_f(list(raw_bytes[c::3])) for c in range(3)
    ]
    out: list[float] = []
    px_count = len(ch_norm[0])
    for i in range(px_count):
        out.append(ch_norm[0][i])
        out.append(ch_norm[1][i])
        out.append(ch_norm[2][i])
    norm = math.sqrt(sum(v * v for v in out)) or 1.0
    inv = 1.0 / norm
    return [v * inv for v in out]


def _to_luma_unit_vec(raw_bytes: bytes) -> list[float]:
    """Normalized perceptual luminance vector (preserved across enchantments/dimming)."""
    n = len(raw_bytes)
    if n < 3:
        return []
    luma = [
        0.299 * raw_bytes[i] + 0.587 * raw_bytes[i + 1] + 0.114 * raw_bytes[i + 2]
        for i in range(0, n - 2, 3)
    ]
    return _to_unit_vec_f(luma)


def _crop_metrics_14(raw14: bytes) -> tuple[float, float]:
    """Return (vertical_gradient, rgb_stddev) on a 14x14 RGB image."""
    n = len(raw14)  # 14*14*3 = 588
    mean = sum(raw14) / n
    stddev = math.sqrt(sum((b - mean) ** 2 for b in raw14) / n)
    v_grad = sum(map(abs, map(sub, raw14[42:], raw14[:-42]))) / 546.0
    return v_grad, stddev


def _cyan_ratio(
    img: Image.Image,
    fx1: float,
    fy1: float,
    fx2: float,
    fy2: float,
    full_height: int,
    y_offset_px: int = 0,
) -> float:
    w, im_h = img.size
    x1 = max(0, min(w - 1, int(fx1 * w)))
    x2 = max(x1 + 1, min(w, int(fx2 * w)))
    y1 = max(0, min(im_h - 1, int(fy1 * full_height) - y_offset_px))
    y2 = max(y1 + 1, min(im_h, int(fy2 * full_height) - y_offset_px))
    sub = img.crop((x1, y1, x2, y2)).resize((32, 32), Image.Resampling.BILINEAR)
    px = list(sub.get_flattened_data() if hasattr(sub, "get_flattened_data") else sub.getdata())
    if not px:
        return 0.0
    return sum(1 for r, g, b in px if b > 170 and g > 130 and (b - r) > 55) / len(px)


def is_stash_open(
    img: Image.Image,
    full_height: int,
    y_offset_px: int = 0,
) -> bool:
    """Detect whether the player's Stash drawer is currently open (cyan border & arrow)."""
    rgb_img = img.convert("RGB") if img.mode != "RGB" else img
    h_full = max(rgb_img.height + y_offset_px, int(full_height))
    arrow = _cyan_ratio(rgb_img, 0.568, 0.190, 0.625, 0.285, h_full, y_offset_px)
    left_edge = _cyan_ratio(rgb_img, 0.564, 0.090, 0.584, 0.295, h_full, y_offset_px)
    bottom_edge = _cyan_ratio(rgb_img, 0.564, 0.270, 0.785, 0.295, h_full, y_offset_px)
    cart_interior = _cyan_ratio(rgb_img, 0.640, 0.120, 0.760, 0.245, h_full, y_offset_px)
    left_tent_bottom = _cyan_ratio(rgb_img, 0.215, 0.270, 0.435, 0.295, h_full, y_offset_px)
    return (
        arrow >= 0.16
        and (left_edge >= 0.12 or bottom_edge >= 0.12)
        and cart_interior <= 0.15
        and left_tent_bottom <= 0.10
    )


@dataclass
class CardFingerprint:
    template_id: str
    title: str
    slots: int
    heroes: tuple[str, ...]
    raw14: bytes
    vec14: list[float]
    vec8: list[float]
    vec14_zrgb: list[float]
    vec14_lum: list[float]
    vec8_lum: list[float]


def _build_fp_from_raw14(
    template_id: str,
    title: str,
    slots: int,
    heroes: list[str],
    raw14: bytes,
) -> CardFingerprint:
    im14 = Image.frombytes("RGB", (14, 14), raw14)
    raw8 = im14.resize((8, 8), Image.Resampling.BILINEAR).tobytes()
    return CardFingerprint(
        template_id=template_id,
        title=title,
        slots=slots,
        heroes=tuple(heroes),
        raw14=raw14,
        vec14=_to_unit_vec(raw14),
        vec8=_to_unit_vec(raw8),
        vec14_zrgb=_to_zrgb_unit_vec(raw14),
        vec14_lum=_to_luma_unit_vec(raw14),
        vec8_lum=_to_luma_unit_vec(raw8),
    )


class VisualCardMatcher:
    """Matches shop-row artwork directly against local Unity _D card textures."""

    def __init__(
        self,
        gamedata: GameData,
        icon_extractor: IconExtractor,
        cache_path: Path,
        skill_cache_path: Path | None = None,
    ) -> None:
        self.gamedata = gamedata
        self.icon_extractor = icon_extractor
        self.cache_path = cache_path
        self.skill_cache_path = skill_cache_path or (
            cache_path.parent / "skill_fingerprints_v1.json.gz"
        )
        self._lock = threading.Lock()
        self._indexed_bundles: set[str] = set()
        self._fps_by_id: dict[str, CardFingerprint] = {}
        self._by_slots: dict[int, list[CardFingerprint]] = {1: [], 2: [], 3: []}
        self._skill_fps_by_id: dict[str, CardFingerprint] = {}
        self._skills_indexed: bool = False
        self._load_cache()
        self._load_skill_cache()

    def _rebuild_slot_index(self) -> None:
        by_s: dict[int, list[CardFingerprint]] = {1: [], 2: [], 3: []}
        for fp in self._fps_by_id.values():
            by_s.setdefault(fp.slots, by_s[1]).append(fp)
        self._by_slots = by_s

    def _load_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            with gzip.open(self.cache_path, "rt", encoding="utf-8") as f:
                payload = json.load(f)
            self._indexed_bundles = set(payload.get("indexed_bundles") or [])
            fps = dict(self._fps_by_id)
            for tid, rec in (payload.get("items") or {}).items():
                raw14 = base64.b64decode(rec["b64"])
                if len(raw14) != 14 * 14 * 3:
                    continue
                fps[tid] = _build_fp_from_raw14(
                    template_id=tid,
                    title=rec["title"],
                    slots=int(rec["slots"]),
                    heroes=rec.get("heroes") or [],
                    raw14=raw14,
                )
            self._fps_by_id = fps
            self._rebuild_slot_index()
            logger.info(
                "VisualCardMatcher cache geladen: %d fingerprints (%d bundels)",
                len(self._fps_by_id),
                len(self._indexed_bundles),
            )
        except Exception as exc:
            logger.warning("Kon art fingerprints cache niet laden: %s", exc)

    def _save_cache_unlocked(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            items_out = {
                tid: {
                    "title": fp.title,
                    "slots": fp.slots,
                    "heroes": list(fp.heroes),
                    "b64": base64.b64encode(fp.raw14).decode("ascii"),
                }
                for tid, fp in self._fps_by_id.items()
            }
            payload = {
                "indexed_bundles": sorted(self._indexed_bundles),
                "items": items_out,
            }
            tmp = self.cache_path.with_suffix(".tmp.gz")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(payload, f)
            tmp.replace(self.cache_path)
        except Exception as exc:
            logger.warning("Kon art fingerprints cache niet opslaan: %s", exc)

    def _load_skill_cache(self) -> None:
        if not self.skill_cache_path.exists():
            return
        try:
            with gzip.open(self.skill_cache_path, "rt", encoding="utf-8") as f:
                payload = json.load(f)
            self._skills_indexed = bool(payload.get("indexed", False))
            fps = dict(self._skill_fps_by_id)
            for tid, rec in (payload.get("skills") or {}).items():
                raw14 = base64.b64decode(rec["b64"])
                if len(raw14) != 14 * 14 * 3:
                    continue
                fps[tid] = _build_fp_from_raw14(
                    template_id=tid,
                    title=rec["title"],
                    slots=1,
                    heroes=rec.get("heroes") or [],
                    raw14=raw14,
                )
            self._skill_fps_by_id = fps
            logger.info(
                "Skill fingerprints geladen: %d skills", len(self._skill_fps_by_id)
            )
        except Exception as exc:
            logger.warning("Kon skill fingerprints cache niet laden: %s", exc)

    def _save_skill_cache_unlocked(self) -> None:
        try:
            self.skill_cache_path.parent.mkdir(parents=True, exist_ok=True)
            out = {
                tid: {
                    "title": fp.title,
                    "heroes": list(fp.heroes),
                    "b64": base64.b64encode(fp.raw14).decode("ascii"),
                }
                for tid, fp in self._skill_fps_by_id.items()
            }
            payload = {"indexed": self._skills_indexed, "skills": out}
            tmp = self.skill_cache_path.with_suffix(".tmp.gz")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(payload, f)
            tmp.replace(self.skill_cache_path)
        except Exception as exc:
            logger.warning("Kon skill fingerprints cache niet opslaan: %s", exc)

    def needs_indexing(self) -> bool:
        paths = self.icon_extractor.get_bundle_paths()
        if any(p.name not in self._indexed_bundles for p in paths):
            return True
        has_skills = self._skills_indexed and bool(self._skill_fps_by_id)
        return not has_skills and self.icon_extractor.skill_bundle_path() is not None

    def reload_cache(self) -> None:
        """Lees de door de icoon-worker geschreven fingerprints in."""
        with self._lock:
            self._load_cache()
            self._load_skill_cache()

    def index_bundle(self, bpath: Path) -> None:
        with self._lock:
            if bpath.name not in self._indexed_bundles:
                self._index_bundle_unlocked(bpath)
                self._save_cache_unlocked()

    def ensure_skills_indexed(self) -> int:
        if not self.icon_extractor.extract_in_process:
            return len(self._skill_fps_by_id)
        if self._skills_indexed and self._skill_fps_by_id:
            return len(self._skill_fps_by_id)
        with self._lock:
            if self._skills_indexed and self._skill_fps_by_id:
                return len(self._skill_fps_by_id)
            t0 = time.monotonic()
            pairs = self.icon_extractor.iter_skill_textures()
            for sk, tex_rgb in pairs:
                inner = _crop_skill_inner(tex_rgb)
                raw14 = inner.resize((14, 14), Image.Resampling.BILINEAR).tobytes()
                self._skill_fps_by_id[sk.id] = _build_fp_from_raw14(
                    template_id=sk.id,
                    title=sk.title,
                    slots=1,
                    heroes=sk.heroes,
                    raw14=raw14,
                )
            if pairs:
                self._skills_indexed = True
                self._save_skill_cache_unlocked()
                logger.info(
                    "Skill-index gebouwd: %d skills in %.2fs",
                    len(self._skill_fps_by_id),
                    time.monotonic() - t0,
                )
            return len(self._skill_fps_by_id)

    def _index_bundle_unlocked(self, bpath: Path) -> int:
        if bpath.name in self._indexed_bundles:
            return 0
        t0 = time.monotonic()
        pairs = self.icon_extractor.iter_bundle_card_textures(bpath)
        added = 0
        for card, tex_rgb in pairs:
            if card.title.startswith("[DEBUG]"):
                continue
            inner = _crop_inner_art(tex_rgb)
            raw14 = inner.resize((14, 14), Image.Resampling.BILINEAR).tobytes()
            self._fps_by_id[card.id] = _build_fp_from_raw14(
                template_id=card.id,
                title=card.title,
                slots=card.slots,
                heroes=card.heroes,
                raw14=raw14,
            )
            added += 1
        self._indexed_bundles.add(bpath.name)
        self._rebuild_slot_index()
        logger.info(
            "Visuele index %s: %d items in %.2fs",
            bpath.name,
            added,
            time.monotonic() - t0,
        )
        return added

    def ensure_hero_indexed(self, hero: str = "") -> None:
        if not self.icon_extractor.extract_in_process:
            return
        target_names: list[str] = []
        if hero and hero in HERO_TO_BUNDLE:
            target_names.append(HERO_TO_BUNDLE[hero])
        target_names.extend(["card_common_assets_all.bundle", "card_neutral_assets_all.bundle"])

        all_paths = {p.name: p for p in self.icon_extractor.get_bundle_paths(hero)}
        missing = [all_paths[n] for n in target_names if n in all_paths and n not in self._indexed_bundles]
        if not missing:
            return
        with self._lock:
            changed = False
            for p in missing:
                if p.name not in self._indexed_bundles:
                    self._index_bundle_unlocked(p)
                    changed = True
            if changed:
                self._save_cache_unlocked()

    def index_all_bundles(self) -> int:
        if not self.icon_extractor.extract_in_process:
            return len(self._fps_by_id)
        paths = self.icon_extractor.get_bundle_paths()
        if not paths:
            return 0
        with self._lock:
            changed = False
            for p in paths:
                if p.name not in self._indexed_bundles:
                    self._index_bundle_unlocked(p)
                    changed = True
            if changed:
                self._save_cache_unlocked()
            return len(self._fps_by_id)

    def _score_crop(
        self,
        crop: Image.Image,
        templates: list[CardFingerprint],
        hero: str = "",
        owned_ids: set[str] | None = None,
        min_c8: float = 0.56,
        min_cos: float = 0.65,
        max_mae: float = 62.0,
        min_comb: float = 0.69,
        owned_min_comb: float = 0.45,
        min_lum: float = 0.45,
        min_zrgb: float = 0.56,
    ) -> tuple[float, CardFingerprint, float] | None:
        im14 = crop.resize((14, 14), Image.Resampling.BILINEAR)
        raw14 = im14.tobytes()

        v_grad, stddev = _crop_metrics_14(raw14)
        if v_grad < 5.5 or stddev < 18.0:
            return None

        raw8 = im14.resize((8, 8), Image.Resampling.BILINEAR).tobytes()
        vec8 = _to_unit_vec(raw8)
        owned_set = owned_ids or set()

        coarse_rgb: list[tuple[float, CardFingerprint]] = []
        for tpl in templates:
            c8 = sum(map(mul, vec8, tpl.vec8))
            if c8 >= min_c8 or (tpl.template_id in owned_set and c8 >= 0.38):
                coarse_rgb.append((c8, tpl))

        vec14_lum: list[float] | None = None
        vec14_zrgb: list[float] | None = None
        best_comb = -1.0
        best_tpl: CardFingerprint | None = None
        best_cos = 0.0

        # Pass 1: Fast RGB coarse -> fine + spatial luminance & Z-RGB structure guards
        if coarse_rgb:
            coarse_rgb.sort(key=lambda t: t[0], reverse=True)
            vec14 = _to_unit_vec(raw14)
            vec14_lum = _to_luma_unit_vec(raw14)
            vec14_zrgb = _to_zrgb_unit_vec(raw14)
            for _, tpl in coarse_rgb[:12]:
                is_owned = tpl.template_id in owned_set
                cos_sim = sum(map(mul, vec14, tpl.vec14))
                mae = sum(abs(a - b) for a, b in zip(raw14, tpl.raw14)) / 588.0
                comb_rgb = 0.72 * cos_sim + 0.28 * max(0.0, 1.0 - mae / 110.0)
                cos_lum = sum(map(mul, vec14_lum, tpl.vec14_lum))
                cos_zrgb = sum(map(mul, vec14_zrgb, tpl.vec14_zrgb))
                hero_bonus = (
                    0.015 if (hero and (hero in tpl.heroes or "Common" in tpl.heroes)) else 0.0
                )

                if is_owned:
                    comb = comb_rgb + 0.04 + hero_bonus
                    if not (cos_lum >= 0.35 and cos_zrgb >= 0.42 and comb >= owned_min_comb):
                        continue
                else:
                    if not (
                        cos_sim >= min_cos
                        and mae <= max_mae
                        and comb_rgb >= min_comb
                        and cos_lum >= min_lum
                        and cos_zrgb >= min_zrgb
                    ):
                        continue
                    comb = comb_rgb + hero_bonus

                if comb > best_comb:
                    best_comb = comb
                    best_tpl = tpl
                    best_cos = cos_sim

        # Pass 2: Enchanted / dimmed fallback only when Pass 1 has no strong match
        if best_comb < 0.76:
            vec8_lum = _to_luma_unit_vec(raw8)
            coarse_lum: list[tuple[float, CardFingerprint]] = []
            for tpl in templates:
                c8l = sum(map(mul, vec8_lum, tpl.vec8_lum))
                if c8l >= 0.70 or (tpl.template_id in owned_set and c8l >= 0.45):
                    coarse_lum.append((c8l, tpl))

            if coarse_lum:
                coarse_lum.sort(key=lambda t: t[0], reverse=True)
                if vec14_lum is None:
                    vec14_lum = _to_luma_unit_vec(raw14)
                if vec14_zrgb is None:
                    vec14_zrgb = _to_zrgb_unit_vec(raw14)
                for _, tpl in coarse_lum[:10]:
                    is_owned = tpl.template_id in owned_set
                    cos_lum = sum(map(mul, vec14_lum, tpl.vec14_lum))
                    cos_zrgb = sum(map(mul, vec14_zrgb, tpl.vec14_zrgb))
                    comb_ench = 0.55 * cos_zrgb + 0.45 * cos_lum - 0.04
                    hero_bonus = (
                        0.015 if (hero and (hero in tpl.heroes or "Common" in tpl.heroes)) else 0.0
                    )

                    if is_owned:
                        comb = comb_ench + 0.04 + hero_bonus
                        if not (cos_lum >= 0.55 and comb >= owned_min_comb):
                            continue
                    else:
                        ench_ok = (cos_lum >= 0.82 and cos_zrgb >= 0.80) or (
                            cos_lum >= 0.86 and cos_zrgb >= 0.72
                        )
                        if not ench_ok:
                            continue
                        comb = comb_ench + hero_bonus

                    if comb > best_comb:
                        best_comb = comb
                        best_tpl = tpl
                        best_cos = max(best_cos, cos_lum)

        if best_tpl is None:
            return None
        return best_comb, best_tpl, best_cos

    def _detect_row_items(
        self,
        img: Image.Image,
        full_height: int,
        y1_ratio: float,
        y2_ratio: float,
        max_items: int,
        hero: str = "",
        max_total_slots: int | None = None,
        owned_ids: set[str] | None = None,
        min_lum: float = 0.52,
        min_zrgb: float = 0.62,
    ) -> list[dict[str, Any]]:
        self.ensure_hero_indexed(hero)
        if not self._fps_by_id:
            return []

        rgb_img = img.convert("RGB") if img.mode != "RGB" else img
        w = rgb_img.width
        h_full = max(rgb_img.height, int(full_height))

        y1 = int(y1_ratio * h_full)
        y2 = min(rgb_img.height, int(y2_ratio * h_full))
        if y2 - y1 < 60:
            return []

        x_start = int(0.21 * w)
        x_end = int(0.79 * w)
        slot_pitch = 0.055 * w
        step_x = max(18, int(0.010 * w))
        half = max(6, step_x // 2)

        hits: list[tuple[float, int, int, int, CardFingerprint, float]] = []

        for slots in (1, 2, 3):
            templates = self._by_slots.get(slots) or []
            if not templates:
                continue
            card_w = int(slots * slot_pitch - 0.008 * w)
            if card_w < 30 or x_end - x_start <= card_w:
                continue

            max_x = x_end - card_w
            seen_x: set[int] = set()
            coarse_hit_xs: list[int] = []

            def _eval_x(x_pos: int) -> bool:
                if x_pos in seen_x or x_pos < x_start or x_pos > max_x:
                    return False
                seen_x.add(x_pos)
                crop = _crop_inner_art(rgb_img.crop((x_pos, y1, x_pos + card_w, y2)))
                res = self._score_crop(
                    crop,
                    templates,
                    hero=hero,
                    owned_ids=owned_ids,
                    min_c8=0.52,
                    min_cos=0.62,
                    max_mae=64.0,
                    min_comb=0.67,
                    min_lum=min_lum,
                    min_zrgb=min_zrgb,
                )
                if res is not None:
                    best_comb, best_tpl, best_cos = res
                    hits.append((best_comb, slots, x_pos, x_pos + card_w, best_tpl, best_cos))
                    return True
                return False

            for x in range(x_start, max_x + 1, step_x):
                if _eval_x(x):
                    coarse_hit_xs.append(x)

            # Refine +/- half-step only around coarse hits
            for hx in coarse_hit_xs:
                _eval_x(hx - half)
                _eval_x(hx + half)

        hits.sort(key=lambda h: h[0], reverse=True)
        kept: list[tuple[float, int, int, int, CardFingerprint, float]] = []
        used_slots = 0
        for h in hits:
            _, sl, x1, x2, _, _ = h
            if max_total_slots is not None and used_slots + sl > max_total_slots:
                continue
            overlaps = False
            for _, _, kx1, kx2, _, _ in kept:
                inter = min(x2, kx2) - max(x1, kx1)
                if inter > 0.25 * min(x2 - x1, kx2 - kx1):
                    overlaps = True
                    break
            if not overlaps:
                kept.append(h)
                used_slots += sl
                if len(kept) >= max_items:
                    break

        kept.sort(key=lambda h: h[2])
        results: list[dict[str, Any]] = []
        for comb, slots, x1, _x2, tpl, cos_sim in kept:
            results.append(
                {
                    "template_id": tpl.template_id,
                    "title": tpl.title,
                    "confidence": round(min(100.0, max(comb, cos_sim) * 100.0), 1),
                    "slots": slots,
                    "x": x1,
                    "source": "visual",
                }
            )
        return results

    def detect_shop_items(
        self,
        img: Image.Image,
        full_height: int,
        hero: str = "",
    ) -> list[dict[str, Any]]:
        """Detect shop items in the upper merchant row using official RGB art."""
        return self._detect_row_items(
            img,
            full_height=full_height,
            y1_ratio=0.314,
            y2_ratio=0.484,
            max_items=5,
            hero=hero,
        )

    def detect_stash_items(
        self,
        img: Image.Image,
        full_height: int,
        hero: str = "",
        owned_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Detect items inside the open 10-slot Stash tray."""
        return self._detect_row_items(
            img,
            full_height=full_height,
            y1_ratio=0.314,
            y2_ratio=0.484,
            max_items=10,
            hero=hero,
            max_total_slots=10,
            owned_ids=owned_ids,
            min_lum=0.52,
            min_zrgb=0.60,
        )

    def detect_board_items(
        self,
        img: Image.Image,
        full_height: int,
        hero: str = "",
        owned_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Detect items on the 10-slot player board using exact slot geometry + DP."""
        self.ensure_hero_indexed(hero)
        if not self._fps_by_id:
            return []

        rgb_img = img.convert("RGB") if img.mode != "RGB" else img
        w = rgb_img.width
        h_full = max(rgb_img.height, int(full_height))
        y1 = int(0.520 * h_full)
        y2 = min(rgb_img.height, int(0.692 * h_full))
        if y2 - y1 < 60:
            return []

        slot_pitch = 0.0547 * w
        board_x0 = 0.2293 * w

        # Evaluate best candidate (slot s, size sl) across micro-offsets
        # choices[s] = list of (sl, dp_value, comb, tpl, cos_sim, x1)
        choices: list[list[tuple[int, float, float, CardFingerprint, float, int]]] = [
            [] for _ in range(10)
        ]

        for s in range(10):
            x_base = int(board_x0 + s * slot_pitch)
            for sl in (1, 2, 3):
                if s + sl > 10:
                    continue
                templates = self._by_slots.get(sl) or []
                if not templates:
                    continue
                card_w = int(sl * slot_pitch - 0.0078 * w)
                best_for_cell: tuple[float, CardFingerprint, float, int] | None = None
                for dx in (-4, 0, 4):
                    x1 = max(0, min(w - card_w, x_base + dx))
                    crop = _crop_inner_art(rgb_img.crop((x1, y1, x1 + card_w, y2)))
                    res = self._score_crop(
                        crop,
                        templates,
                        hero=hero,
                        owned_ids=owned_ids,
                        min_c8=0.46,
                        min_cos=0.60,
                        max_mae=62.0,
                        min_comb=0.64,
                        owned_min_comb=0.45,
                        min_zrgb=0.56,
                    )
                    if res is not None:
                        comb, tpl, cos_sim = res
                        if best_for_cell is None or comb > best_for_cell[0]:
                            best_for_cell = (comb, tpl, cos_sim, x1)

                if best_for_cell is not None:
                    comb, tpl, cos_sim, x1 = best_for_cell
                    dp_val = max(0.01, comb - 0.48) * sl + 0.02 * (sl - 1)
                    choices[s].append((sl, dp_val, comb, tpl, cos_sim, x1))

        # 1D Dynamic Programming over slots 0..10
        dp_score = [0.0] * 11
        dp_pick: list[tuple[int, float, CardFingerprint, float, int] | None] = [None] * 10
        for s in range(9, -1, -1):
            best_s = dp_score[s + 1]
            best_pick = None
            for sl, dp_val, comb, tpl, cos_sim, x1 in choices[s]:
                cand = dp_val + dp_score[s + sl]
                if cand > best_s:
                    best_s = cand
                    best_pick = (sl, comb, tpl, cos_sim, x1)
            dp_score[s] = best_s
            dp_pick[s] = best_pick

        results: list[dict[str, Any]] = []
        s = 0
        while s < 10:
            pick = dp_pick[s]
            if pick is None:
                s += 1
                continue
            sl, comb, tpl, cos_sim, x1 = pick
            results.append(
                {
                    "template_id": tpl.template_id,
                    "title": tpl.title,
                    "confidence": round(min(100.0, max(comb, cos_sim) * 100.0), 1),
                    "slots": sl,
                    "slot_start": s,
                    "x": x1,
                    "source": "visual",
                }
            )
            s += sl
        return results

    def detect_skill_choices(
        self,
        img: Image.Image,
        full_height: int,
        hero: str = "",
    ) -> list[dict[str, Any]]:
        """Detect circular skill tokens in center choice screens."""
        self.ensure_skills_indexed()
        templates = list(self._skill_fps_by_id.values())
        if not templates:
            return []

        rgb_img = img.convert("RGB") if img.mode != "RGB" else img
        w = rgb_img.width
        h_full = max(rgb_img.height, int(full_height))
        x_start = int(0.24 * w)
        x_end = int(0.76 * w)
        step_x = max(12, int(0.007 * w))
        half = max(5, step_x // 2)

        y_centers = [int(0.39 * h_full), int(0.41 * h_full), int(0.43 * h_full)]
        diameters = [int(0.098 * h_full), int(0.112 * h_full)]
        hits: list[tuple[float, int, int, CardFingerprint, float]] = []

        for diam in diameters:
            if diam < 40:
                continue
            max_x = x_end - diam
            if max_x <= x_start:
                continue
            for yc in y_centers:
                y1 = max(0, yc - diam // 2)
                y2 = min(rgb_img.height, y1 + diam)
                if y2 - y1 < 40:
                    continue
                seen_x: set[int] = set()
                coarse_xs: list[int] = []

                def _eval_skill_x(xp: int) -> bool:
                    if xp in seen_x or xp < x_start or xp > max_x:
                        return False
                    seen_x.add(xp)
                    crop = _crop_skill_inner(rgb_img.crop((xp, y1, xp + diam, y2)))
                    res = self._score_crop(
                        crop,
                        templates,
                        hero=hero,
                        min_c8=0.56,
                        min_cos=0.64,
                        max_mae=60.0,
                        min_comb=0.68,
                        min_lum=0.58,
                        min_zrgb=0.56,
                    )
                    if res is not None:
                        comb, tpl, cos_sim = res
                        if comb >= 0.75 and cos_sim >= 0.72:
                            hits.append((comb, xp, xp + diam, tpl, cos_sim))
                        return True
                    return False

                for x in range(x_start, max_x + 1, step_x):
                    if _eval_skill_x(x):
                        coarse_xs.append(x)
                for hx in coarse_xs:
                    _eval_skill_x(hx - half)
                    _eval_skill_x(hx + half)

        hits.sort(key=lambda h: h[0], reverse=True)
        kept: list[tuple[float, int, int, CardFingerprint, float]] = []
        for h in hits:
            _, x1, x2, _, _ = h
            overlaps = False
            for _, kx1, kx2, _, _ in kept:
                inter = min(x2, kx2) - max(x1, kx1)
                if inter > 0.25 * min(x2 - x1, kx2 - kx1):
                    overlaps = True
                    break
            if not overlaps:
                kept.append(h)
                if len(kept) >= 5:
                    break

        kept.sort(key=lambda h: h[1])
        return [
            {
                "template_id": tpl.template_id,
                "title": tpl.title,
                "confidence": round(min(100.0, max(comb, cos_sim) * 100.0), 1),
                "x": x1,
                "source": "visual_skill",
            }
            for comb, x1, _x2, tpl, cos_sim in kept
        ]
