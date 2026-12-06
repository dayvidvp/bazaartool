"""Windows screen capture, WinRT OCR worker wrapper, card matcher, and hover-scan."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Coroutine

import mss
from PIL import Image, ImageOps
from rapidfuzz import fuzz, process

from .config import LAST_CAPTURE_PNG
from .gamedata import ENCHANTMENT_NAMES, CardItem, GameData, normalize_enchantment
from .i18n import tr
from .visual_matcher import is_stash_open

_RE_ENCH_PREFIX = re.compile(
    r"\b(" + "|".join(ENCHANTMENT_NAMES) + r")\s+", re.IGNORECASE
)

if False:  # type-checking import
    from .visual_matcher import VisualCardMatcher

logger = logging.getLogger(__name__)

WIN_OCR_PS1 = Path(__file__).resolve().parent / "win_ocr.ps1"

_IGNORED_EXES = {
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "code.exe",
    "explorer.exe",
}
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DWMWA_EXTENDED_FRAME_BOUNDS = 9


def _enable_dpi_awareness() -> None:
    """Ensure GetWindowRect, GetCursorPos, and mss share physical pixel coordinates."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


_enable_dpi_awareness()

UI_NOISE_WORDS = {
    "gold",
    "sell",
    "buy",
    "skip",
    "day",
    "hour",
    "exit",
    "reroll",
    "bronze",
    "silver",
    "diamond",
    "legendary",
    "small",
    "medium",
    "large",
    "item",
    "skill",
    "shop",
    "merchant",
    "stash",
    "board",
    "passive",
    "active",
    "cooldown",
    "damage",
    "shield",
    "burn",
    "poison",
    "heal",
    "regen",
    "haste",
    "slow",
    "freeze",
    "crit",
    "ammo",
    "weapon",
    "tool",
    "friend",
    "relic",
    "food",
    "apparel",
    "property",
    "toy",
    "tech",
    "aquatic",
    "potion",
}


def _get_process_exe_name(pid: int) -> str:
    kernel32 = ctypes.windll.kernel32
    h = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        sz = ctypes.wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _get_window_rect_physical(hwnd: int) -> dict[str, int] | None:
    rect = ctypes.wintypes.RECT()
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd,
            _DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr != 0:
            raise OSError(hr)
    except Exception:
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w < 400 or h < 300 or rect.left < -10000 or rect.top < -10000:
        return None
    return {"left": rect.left, "top": rect.top, "width": w, "height": h}


def _find_bazaar_window_rect() -> dict[str, int] | None:
    """Return {left, top, width, height} of TheBazaar.exe window if visible (never browsers)."""
    try:
        user32 = ctypes.windll.user32
        found: list[dict[str, int]] = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(
            ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM
        )

        def _cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

            pid = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            exe = _get_process_exe_name(pid.value).lower()
            if exe in _IGNORED_EXES:
                return True

            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            cls_name = cls_buf.value

            is_game = exe in ("thebazaar.exe", "the bazaar.exe") or (
                cls_name == "UnityWndClass" and "bazaar" in title.lower()
            )
            if is_game:
                rect = _get_window_rect_physical(hwnd)
                if rect:
                    found.append(rect)
                    return False
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return found[0] if found else None
    except Exception:
        return None


_MONITORS_CACHE_TTL_S = 15.0
_monitors_cache_lock = threading.Lock()
_monitors_cache_ts: float = 0.0
_monitors_cache: list[dict[str, Any]] = []


def list_monitors(force_refresh: bool = False) -> list[dict[str, Any]]:
    """Return all physical monitors from mss.MSS(), cached briefly to avoid repeated GDI enumeration."""
    global _monitors_cache_ts, _monitors_cache
    now = time.monotonic()
    with _monitors_cache_lock:
        if not force_refresh and _monitors_cache and (now - _monitors_cache_ts) < _MONITORS_CACHE_TTL_S:
            return [dict(m) for m in _monitors_cache]

        with mss.MSS() as sct:
            out: list[dict[str, Any]] = []
            for idx, mon in enumerate(sct.monitors[1:], start=1):
                is_primary = bool(mon.get("is_primary"))
                label = f"Monitor {idx} — {mon['width']}×{mon['height']}"
                if is_primary:
                    label += " " + tr("ocr.primary")
                out.append(
                    {
                        "index": idx,
                        "left": int(mon["left"]),
                        "top": int(mon["top"]),
                        "width": int(mon["width"]),
                        "height": int(mon["height"]),
                        "is_primary": is_primary,
                        "label": label,
                    }
                )
        _monitors_cache = [dict(m) for m in out]
        _monitors_cache_ts = time.monotonic()
        return out


def _get_cursor_pos() -> tuple[int, int]:
    pt = ctypes.wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


OCR_STARTUP_TIMEOUT_S = 20.0
OCR_RESPONSE_TIMEOUT_S = 10.0


def _readline_with_timeout(proc: subprocess.Popen[str], timeout: float) -> str:
    """readline() on proc.stdout, killing proc if it takes longer than timeout.

    Killing the process closes its stdout, which unblocks readline() so the
    caller (holding the OCR lock) can never hang forever.
    """
    assert proc.stdout is not None
    timed_out = threading.Event()

    def _expire() -> None:
        timed_out.set()
        try:
            proc.kill()
        except Exception:
            pass

    timer = threading.Timer(timeout, _expire)
    timer.daemon = True
    timer.start()
    try:
        line = proc.stdout.readline()
    finally:
        timer.cancel()
    if timed_out.is_set():
        raise TimeoutError(tr("ocr.timeout", seconds=f"{timeout:.0f}"))
    return line


class OcrWorker:
    """Thread-safe persistent PowerShell Windows.Media.Ocr subprocess."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            self._ensure_started()

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(WIN_OCR_PS1),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            # stderr is never read; a PIPE could fill up and block PowerShell.
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=creation_flags,
        )
        assert self._proc.stdout is not None
        ready = _readline_with_timeout(self._proc, OCR_STARTUP_TIMEOUT_S).strip()
        if ready != "READY":
            logger.warning("win_ocr.ps1 unexpected startup line: %s", ready)

    def recognize_file(self, image_path: Path) -> list[dict[str, Any]]:
        abs_path = str(image_path.resolve())
        with self._lock:
            for attempt in range(2):
                try:
                    self._ensure_started()
                    assert self._proc is not None
                    assert self._proc.stdin is not None
                    assert self._proc.stdout is not None
                    self._proc.stdin.write(abs_path + "\n")
                    self._proc.stdin.flush()
                    raw = _readline_with_timeout(self._proc, OCR_RESPONSE_TIMEOUT_S).strip()
                    if not raw:
                        raise RuntimeError("Empty OCR response")
                    data = json.loads(raw)
                    if not data.get("ok"):
                        logger.warning("OCR error: %s", data.get("error"))
                        return []
                    lines = data.get("lines") or []
                    if isinstance(lines, dict):
                        lines = [lines]
                    return lines
                except Exception as exc:
                    logger.warning("OCR worker attempt %d failed: %s", attempt + 1, exc)
                    self.stop_unlocked()
            return []

    def stop_unlocked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin and self._proc.poll() is None:
                    self._proc.stdin.write("EXIT\n")
                    self._proc.stdin.flush()
            except Exception:
                pass
            try:
                self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=1.0)
                except Exception:
                    pass
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            self._proc = None

    def stop(self) -> None:
        with self._lock:
            self.stop_unlocked()


def _preprocess_high_contrast(img: Image.Image) -> Image.Image:
    """Upscale and isolate bright tooltip/title text for better WinRT OCR recall."""
    w, h = img.size
    up = img.resize((int(w * 1.5), int(h * 1.5)), Image.Resampling.LANCZOS)
    gray = up.convert("L")
    # Boost bright white/gold text against dark card banners
    bw = gray.point(lambda p: 0 if p > 145 else 255)
    return ImageOps.autocontrast(bw).convert("RGB")


def _clean_phrase(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9'\-\s]", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _synthesize_wrapped_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Append combined 2-line candidates for wrapped card/shop titles."""
    work_lines: list[dict[str, Any]] = list(lines)
    sorted_lines = sorted(
        lines, key=lambda ln: (int(ln.get("y") or 0), int(ln.get("x") or 0))
    )
    for i in range(len(sorted_lines) - 1):
        l1, l2 = sorted_lines[i], sorted_lines[i + 1]
        t1 = str(l1.get("text") or "").strip()
        t2 = str(l2.get("text") or "").strip()
        if not t1 or not t2:
            continue
        x1, y1 = int(l1.get("x") or 0), int(l1.get("y") or 0)
        w1, h1 = int(l1.get("w") or 0), int(l1.get("h") or 0)
        x2, y2, w2 = int(l2.get("x") or 0), int(l2.get("y") or 0), int(l2.get("w") or 0)
        gap = y2 - (y1 + h1)
        max_gap = max(28, int(max(h1, 14) * 1.6))
        if 0 <= gap <= max_gap:
            cx1 = x1 + w1 / 2.0
            cx2 = x2 + w2 / 2.0
            if (w1 == 0 and w2 == 0) or abs(cx1 - cx2) <= max(w1, w2, 80):
                work_lines.append({"text": f"{t1} {t2}", "x": min(x1, x2), "y": y1})
    return work_lines


def _match_ocr_lines_by_table(
    lines: list[dict[str, Any]],
    lookup: dict[str, Any],
    *,
    hero: str = "",
    max_y_ratio: float | None = None,
    img_height: int = 1080,
    thresholds: tuple[float, float, float] = (88.0, 80.0, 76.0),
    allow_short_exact: bool = False,
    filter_fn: Any | None = None,
    source_tag: str | None = None,
    detect_enchantment: bool = False,
) -> list[dict[str, Any]]:
    if not lines or not lookup:
        return []
    titles_l = list(lookup.keys())
    matched: dict[str, dict[str, Any]] = {}
    t_short, t_med, t_long = thresholds

    for line in _synthesize_wrapped_lines(lines):
        raw_text = str(line.get("text") or "").strip()
        if not raw_text:
            continue
        y = int(line.get("y") or 0)
        if max_y_ratio is not None and img_height > 0 and y > max_y_ratio * img_height:
            continue

        cleaned = _clean_phrase(raw_text)
        if len(cleaned) < 3:
            continue

        words = cleaned.split()
        candidates: list[str] = [cleaned]
        for n in range(1, min(5, len(words) + 1)):
            for i in range(len(words) - n + 1):
                seg = " ".join(words[i : i + n])
                seg_l = seg.lower()
                if seg_l not in UI_NOISE_WORDS and (
                    len(seg) >= 4 or (allow_short_exact and seg_l in lookup)
                ):
                    candidates.append(seg)

        for cand in candidates:
            cand_l = cand.lower()
            if cand_l in UI_NOISE_WORDS:
                continue
            obj = lookup.get(cand_l)
            score = 100.0 if obj is not None else 0.0
            if obj is None:
                res = process.extractOne(cand_l, titles_l, scorer=fuzz.ratio)
                if not res:
                    continue
                matched_title_l, score, _ = res
                tlen = len(matched_title_l)
                min_thresh = t_short if tlen <= 5 else (t_med if tlen <= 10 else t_long)
                if score < min_thresh:
                    continue
                obj = lookup[matched_title_l]

            if filter_fn and not filter_fn(obj):
                continue

            adj_score = score
            heroes = getattr(obj, "heroes", ()) or ()
            if hero and (hero in heroes or "Common" in heroes):
                adj_score += 2.0

            prev = matched.get(obj.id)
            if prev is None or adj_score > prev["_sort_score"]:
                entry: dict[str, Any] = {
                    "template_id": obj.id,
                    "title": obj.title,
                    "confidence": round(min(100.0, score), 1),
                    "raw_text": raw_text,
                    "y": y,
                    "_sort_score": adj_score,
                }
                if detect_enchantment:
                    m_ench = _RE_ENCH_PREFIX.search(cleaned)
                    if m_ench:
                        ench = normalize_enchantment(m_ench.group(1))
                        if ench and not obj.title.lower().startswith(ench.lower()):
                            entry["enchantment"] = ench
                if source_tag:
                    entry["source"] = source_tag
                matched[obj.id] = entry

    out = sorted(matched.values(), key=lambda x: (-x["_sort_score"], x["y"]))
    for item in out:
        item.pop("_sort_score", None)
    return out


def match_ocr_lines_to_cards(
    lines: list[dict[str, Any]],
    gamedata: GameData,
    hero: str = "",
    owned_ids: set[str] | None = None,
    max_y_ratio: float | None = None,
    img_height: int = 1080,
    exclude_owned: bool = False,
) -> list[dict[str, Any]]:
    """Match OCR lines against GameData playable item titles using rapidfuzz."""
    if not gamedata.loaded or not lines:
        return []
    owned_set = owned_ids or set()
    return _match_ocr_lines_by_table(
        lines,
        gamedata.items_by_title_lower,
        hero=hero,
        max_y_ratio=max_y_ratio,
        img_height=img_height,
        thresholds=(88.0, 80.0, 76.0),
        allow_short_exact=True,
        filter_fn=lambda c: c.is_playable and not (exclude_owned and c.id in owned_set),
        detect_enchantment=True,
    )


def match_ocr_lines_to_skills(
    lines: list[dict[str, Any]],
    gamedata: GameData,
    hero: str = "",
    max_y_ratio: float | None = None,
    img_height: int = 1080,
) -> list[dict[str, Any]]:
    """Match OCR lines against GameData playable skill titles."""
    if not gamedata.loaded or not lines:
        return []
    return _match_ocr_lines_by_table(
        lines,
        gamedata.skills_by_title_lower,
        hero=hero,
        max_y_ratio=max_y_ratio,
        img_height=img_height,
        thresholds=(88.0, 82.0, 78.0),
        allow_short_exact=False,
        filter_fn=lambda sk: sk.is_playable and not sk.title.startswith("[DEBUG]"),
        source_tag="ocr_skill",
    )


def match_ocr_lines_to_encounters(
    lines: list[dict[str, Any]],
    gamedata: GameData,
    max_y_ratio: float | None = None,
    img_height: int = 1080,
) -> list[dict[str, Any]]:
    """Match OCR lines against shop/encounter titles and unique shop descriptions."""
    if not gamedata.loaded or not lines:
        return []

    by_id: dict[str, dict[str, Any]] = {}
    title_hits = _match_ocr_lines_by_table(
        lines,
        gamedata.encounters_by_title_lower,
        hero="",
        max_y_ratio=max_y_ratio,
        img_height=img_height,
        thresholds=(90.0, 84.0, 80.0),
        allow_short_exact=False,
        source_tag="ocr_shop",
    )
    for hit in title_hits:
        by_id[hit["template_id"]] = hit

    # Also match distinctive unique shop/vendor descriptions (e.g. "Sells Large items" -> Pol)
    desc_counts: dict[str, int] = {}
    unique_descs: dict[str, Any] = {}
    for enc in gamedata.playable_encounters:
        dl = enc.description.strip().lower()
        if len(dl) >= 10 and (enc.is_shop or enc.is_skill_vendor or enc.is_upgrade_or_enchant):
            desc_counts[dl] = desc_counts.get(dl, 0) + 1
            unique_descs[dl] = enc
    unique_descs = {dl: enc for dl, enc in unique_descs.items() if desc_counts.get(dl, 0) == 1}

    if unique_descs:
        desc_keys = list(unique_descs.keys())
        for line in _synthesize_wrapped_lines(lines):
            raw_text = str(line.get("text") or "").strip()
            if not raw_text:
                continue
            y = int(line.get("y") or 0)
            if max_y_ratio is not None and img_height > 0 and y > max_y_ratio * img_height:
                continue
            cleaned = _clean_phrase(raw_text).lower()
            if len(cleaned) < 10:
                continue
            res = process.extractOne(cleaned, desc_keys, scorer=fuzz.ratio)
            if not res:
                continue
            dl, score, _ = res
            if score >= 88.0:
                enc = unique_descs[dl]
                prev = by_id.get(enc.id)
                conf = round(min(100.0, score - 1.0), 1)
                if prev is None or conf > prev["confidence"]:
                    by_id[enc.id] = {
                        "template_id": enc.id,
                        "title": enc.title,
                        "confidence": conf,
                        "raw_text": raw_text,
                        "y": y,
                        "source": "ocr_shop",
                    }

    return sorted(by_id.values(), key=lambda x: (-x["confidence"], x["y"]))


class OcrScanner:
    """Coordinates screen/cursor capture, WinRT OCR, and hover-scan loop."""

    def __init__(
        self,
        gamedata: GameData,
        worker: OcrWorker,
        capture_target: str = "primary",
        visual_matcher: Any | None = None,
    ) -> None:
        self.gamedata = gamedata
        self.worker = worker
        self.capture_target: str = capture_target or "primary"
        self.visual_matcher = visual_matcher
        self.last_raw_lines: list[dict[str, Any]] = []
        self.last_scan_info: str = ""

    def _run_dual_ocr(self, img: Image.Image, save_preview: bool = True) -> list[dict[str, Any]]:
        if save_preview:
            LAST_CAPTURE_PNG.parent.mkdir(parents=True, exist_ok=True)
            img.save(LAST_CAPTURE_PNG)

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = Path(tmpdir) / "orig.png"
            p2 = Path(tmpdir) / "contrast.png"
            # Upscale 1.5x for sharper WinRT OCR on small UI fonts
            w, h = img.size
            up = img.resize((int(w * 1.5), int(h * 1.5)), Image.Resampling.LANCZOS)
            up.save(p1)
            _preprocess_high_contrast(img).save(p2)

            lines1 = self.worker.recognize_file(p1)
            lines2 = self.worker.recognize_file(p2)

        # Scale coordinates back to original image dimensions & deduplicate
        merged: list[dict[str, Any]] = []
        seen_texts: set[str] = set()
        for ln in lines1 + lines2:
            txt = str(ln.get("text") or "").strip()
            key = txt.lower()
            if txt and key not in seen_texts:
                seen_texts.add(key)
                merged.append(
                    {
                        "text": txt,
                        "x": int((ln.get("x") or 0) / 1.5),
                        "y": int((ln.get("y") or 0) / 1.5),
                        "w": int((ln.get("w") or 0) / 1.5),
                        "h": int((ln.get("h") or 0) / 1.5),
                    }
                )
        return merged

    def _clamp_to_virtual_screen(
        self, rect: dict[str, int], virt: dict[str, int]
    ) -> dict[str, int]:
        v_left, v_top = int(virt["left"]), int(virt["top"])
        v_right = v_left + int(virt["width"])
        v_bottom = v_top + int(virt["height"])
        left = max(v_left, int(rect["left"]))
        top = max(v_top, int(rect["top"]))
        right = min(v_right, int(rect["left"]) + int(rect["width"]))
        bottom = min(v_bottom, int(rect["top"]) + int(rect["height"]))
        return {
            "left": left,
            "top": top,
            "width": max(120, right - left),
            "height": max(120, bottom - top),
        }

    def resolve_target_rect(self) -> tuple[dict[str, int], str]:
        with mss.MSS() as sct:
            virt = sct.monitors[0]
            phys = sct.monitors[1:] or [virt]
            primary = next((m for m in phys if m.get("is_primary")), phys[0])

            if self.capture_target.startswith("monitor:"):
                try:
                    idx = int(self.capture_target.split(":", 1)[1])
                    if 1 <= idx <= len(phys):
                        m = phys[idx - 1]
                        rect = {
                            "left": int(m["left"]),
                            "top": int(m["top"]),
                            "width": int(m["width"]),
                            "height": int(m["height"]),
                        }
                        return self._clamp_to_virtual_screen(rect, virt), f"Monitor {idx} ({rect['width']}×{rect['height']})"
                except Exception:
                    pass

            # Always target primary monitor ("primary" / "auto" / default)
            rect = {
                "left": int(primary["left"]),
                "top": int(primary["top"]),
                "width": int(primary["width"]),
                "height": int(primary["height"]),
            }
            return self._clamp_to_virtual_screen(rect, virt), tr("ocr.main_screen", width=rect["width"], height=rect["height"])

    def capture_game_region(
        self, top_ratio: float = 0.80
    ) -> tuple[Image.Image, str, int]:
        rect, desc = self.resolve_target_rect()
        with mss.MSS() as sct:
            crop = {
                "left": rect["left"],
                "top": rect["top"],
                "width": rect["width"],
                "height": max(150, int(rect["height"] * top_ratio)),
            }
            shot = sct.grab(crop)
            return (
                Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX"),
                desc,
                int(rect["height"]),
            )

    def capture_cursor_box(
        self, box_w: int | None = None, box_h: int | None = None
    ) -> tuple[Image.Image | None, str]:
        cx, cy = _get_cursor_pos()
        rect, desc = self.resolve_target_rect()
        in_target = (
            rect["left"] <= cx < rect["left"] + rect["width"]
            and rect["top"] <= cy < rect["top"] + rect["height"]
        )
        if not in_target:
            return None, desc

        bw = box_w or min(1150, max(640, int(rect["width"] * 0.45)))
        bh = box_h or min(780, max(480, int(rect["height"] * 0.55)))

        with mss.MSS() as sct:
            left = max(rect["left"], min(rect["left"] + rect["width"] - 120, cx - bw // 2))
            top = max(rect["top"], min(rect["top"] + rect["height"] - 120, cy - bh // 2))
            width = min(bw, rect["left"] + rect["width"] - left)
            height = min(bh, rect["top"] + rect["height"] - top)
            shot = sct.grab(
                {
                    "left": int(left),
                    "top": int(top),
                    "width": max(120, int(width)),
                    "height": max(120, int(height)),
                }
            )
            return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX"), desc

    def check_stash_open_fast(self) -> bool:
        """Fast lightweight check of the top stash-chest strip without disk writes or OCR."""
        rect, _ = self.resolve_target_rect()
        h = int(rect["height"])
        y_off = int(0.08 * h)
        strip_h = max(60, int(0.22 * h))
        with mss.MSS() as sct:
            shot = sct.grab(
                {
                    "left": int(rect["left"]),
                    "top": int(rect["top"]) + y_off,
                    "width": int(rect["width"]),
                    "height": strip_h,
                }
            )
            strip = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return is_stash_open(strip, full_height=h, y_offset_px=y_off)

    def scan_stash(
        self,
        hero: str = "",
        owned_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Capture game region and detect items inside the currently open Stash."""
        if self.visual_matcher is None:
            return []
        img, desc, full_height = self.capture_game_region(top_ratio=0.80)
        LAST_CAPTURE_PNG.parent.mkdir(parents=True, exist_ok=True)
        img.save(LAST_CAPTURE_PNG)
        matches = self.visual_matcher.detect_stash_items(
            img, full_height=full_height, hero=hero, owned_ids=owned_ids
        )
        names = ", ".join(m["title"] for m in matches)
        self.last_scan_info = tr("ocr.stash_sync", desc=desc, count=len(matches), names=names or tr("word.none_lower"))
        return matches

    def scan_choices(
        self,
        hero: str = "",
        owned_ids: set[str] | None = None,
        choice_kind: str = "auto",
    ) -> dict[str, Any]:
        """Detect offered items, skills, shops/encounters, or an open Stash on the target monitor."""
        img, desc, full_height = self.capture_game_region(top_ratio=0.80)
        LAST_CAPTURE_PNG.parent.mkdir(parents=True, exist_ok=True)
        img.save(LAST_CAPTURE_PNG)

        if is_stash_open(img, full_height=full_height):
            stash_items = (
                self.visual_matcher.detect_stash_items(
                    img, full_height=full_height, hero=hero, owned_ids=owned_ids
                )
                if self.visual_matcher is not None
                else []
            )
            self.last_raw_lines = [
                {
                    "text": f"{tr('ocr.visual_stash')} {m['title']} ({m['confidence']}%)",
                    "x": m.get("x", 0),
                    "y": 0,
                }
                for m in stash_items
            ][:40]
            self.last_scan_info = (
                tr("ocr.stash_detected", desc=desc, count=len(stash_items))
            )
            return {
                "mode": "stash",
                "stash_items": stash_items,
                "items": [],
                "skills": [],
                "encounters": [],
            }

        items_out: list[dict[str, Any]] = []
        skills_out: list[dict[str, Any]] = []
        encounters_out: list[dict[str, Any]] = []
        raw_lines: list[dict[str, Any]] = []

        def _dedupe_append(dst: list[dict[str, Any]], src: list[dict[str, Any]], min_conf: float = 0.0, limit: int = 6) -> None:
            seen = {x["template_id"] for x in dst}
            for m in src:
                if len(dst) >= limit:
                    break
                if m["template_id"] in seen:
                    continue
                if float(m.get("confidence", 0.0)) < min_conf:
                    continue
                seen.add(m["template_id"])
                dst.append(m)

        if choice_kind == "shop_choice":
            lines = self._run_dual_ocr(img, save_preview=False)
            raw_lines = lines
            _dedupe_append(
                encounters_out,
                match_ocr_lines_to_encounters(lines, self.gamedata, max_y_ratio=0.68, img_height=full_height),
                limit=5,
            )
            _dedupe_append(
                skills_out,
                match_ocr_lines_to_skills(lines, self.gamedata, hero=hero, max_y_ratio=0.68, img_height=full_height),
                limit=5,
            )
            if not encounters_out and not skills_out:
                if self.visual_matcher is not None:
                    _dedupe_append(items_out, self.visual_matcher.detect_shop_items(img, full_height=full_height, hero=hero))
                _dedupe_append(
                    items_out,
                    match_ocr_lines_to_cards(lines, self.gamedata, hero=hero, owned_ids=owned_ids, max_y_ratio=0.68, img_height=full_height),
                    min_conf=84.0 if items_out else 0.0,
                )
        elif choice_kind in ("skill_shop", "level_up", "loot", "event", "pedestal", "encounter"):
            if self.visual_matcher is not None:
                _dedupe_append(items_out, self.visual_matcher.detect_shop_items(img, full_height=full_height, hero=hero))
                _dedupe_append(skills_out, self.visual_matcher.detect_skill_choices(img, full_height=full_height, hero=hero))
            lines = self._run_dual_ocr(img, save_preview=False)
            raw_lines = lines
            _dedupe_append(
                items_out,
                match_ocr_lines_to_cards(lines, self.gamedata, hero=hero, owned_ids=owned_ids, max_y_ratio=0.68, img_height=full_height),
                min_conf=84.0 if items_out else 0.0,
            )
            _dedupe_append(
                skills_out,
                match_ocr_lines_to_skills(lines, self.gamedata, hero=hero, max_y_ratio=0.68, img_height=full_height),
                min_conf=84.0 if skills_out else 0.0,
            )
            _dedupe_append(
                encounters_out,
                match_ocr_lines_to_encounters(lines, self.gamedata, max_y_ratio=0.68, img_height=full_height),
                min_conf=84.0,
            )
        else:
            # Fast path for item_shop / auto / none
            if self.visual_matcher is not None:
                _dedupe_append(items_out, self.visual_matcher.detect_shop_items(img, full_height=full_height, hero=hero))
            if len(items_out) < 3:
                lines = self._run_dual_ocr(img, save_preview=False)
                raw_lines = lines
                _dedupe_append(
                    items_out,
                    match_ocr_lines_to_cards(lines, self.gamedata, hero=hero, owned_ids=owned_ids, max_y_ratio=0.65, img_height=full_height),
                    min_conf=84.0 if items_out else 0.0,
                )
                _dedupe_append(
                    skills_out,
                    match_ocr_lines_to_skills(lines, self.gamedata, hero=hero, max_y_ratio=0.65, img_height=full_height),
                )
                if not items_out:
                    if self.visual_matcher is not None:
                        _dedupe_append(skills_out, self.visual_matcher.detect_skill_choices(img, full_height=full_height, hero=hero))
                    _dedupe_append(
                        encounters_out,
                        match_ocr_lines_to_encounters(lines, self.gamedata, max_y_ratio=0.65, img_height=full_height),
                        min_conf=86.0,
                    )

        vis_raw = (
            [{"text": f"{tr('ocr.visual')} {m['title']} ({m['confidence']}%)", "x": m.get("x", 0), "y": 0} for m in items_out if m.get("source") == "visual"]
            + [{"text": f"{tr('ocr.visual_skill')} {m['title']} ({m['confidence']}%)", "x": m.get("x", 0), "y": 0} for m in skills_out if m.get("source") == "visual_skill"]
        )
        self.last_raw_lines = (vis_raw + raw_lines)[:40]
        parts = []
        if items_out:
            parts.append(f"Items({len(items_out)}): " + ", ".join(m["title"] for m in items_out))
        if skills_out:
            parts.append(f"Skills({len(skills_out)}): " + ", ".join(m["title"] for m in skills_out))
        if encounters_out:
            parts.append(f"Shops({len(encounters_out)}): " + ", ".join(m["title"] for m in encounters_out))
        self.last_scan_info = tr(
            "ocr.target",
            desc=desc,
            details=" | ".join(parts) if parts else tr("ocr.no_choices", count=len(raw_lines)),
        )
        return {
            "mode": "shop",
            "stash_items": [],
            "items": items_out[:6],
            "skills": skills_out[:6],
            "encounters": encounters_out[:6],
        }

    def scan_screen(
        self, hero: str = "", owned_ids: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return self.scan_choices(hero=hero, owned_ids=owned_ids, choice_kind="auto")["items"]

    def scan_board(
        self, hero: str = "", owned_ids: set[str] | None = None
    ) -> list[dict[str, Any]]:
        if self.visual_matcher is None:
            return []
        img, desc, full_height = self.capture_game_region(top_ratio=0.80)
        LAST_CAPTURE_PNG.parent.mkdir(parents=True, exist_ok=True)
        img.save(LAST_CAPTURE_PNG)
        matches = self.visual_matcher.detect_board_items(
            img, full_height=full_height, hero=hero, owned_ids=owned_ids
        )
        names = ", ".join(m["title"] for m in matches)
        self.last_scan_info = tr("ocr.board_sync", desc=desc, count=len(matches), names=names or tr("word.none_lower"))
        return matches

    def scan_cursor_choices(
        self, hero: str = "", owned_ids: set[str] | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        img, desc = self.capture_cursor_box()
        if img is None:
            self.last_scan_info = tr("ocr.hover_wait", desc=desc)
            return {"items": [], "skills": [], "encounters": []}
        lines = self._run_dual_ocr(img, save_preview=True)
        self.last_raw_lines = lines[:30]
        items = match_ocr_lines_to_cards(
            lines, self.gamedata, hero=hero, owned_ids=owned_ids, exclude_owned=False
        )[:3]
        skills = match_ocr_lines_to_skills(lines, self.gamedata, hero=hero)[:3]
        encounters = match_ocr_lines_to_encounters(lines, self.gamedata)[:3]
        self.last_scan_info = tr(
            "ocr.hover_result",
            desc=desc,
            lines=len(lines),
            items=len(items),
            skills=len(skills),
            shops=len(encounters),
        )
        return {"items": items, "skills": skills, "encounters": encounters}

    def scan_near_cursor(
        self, hero: str = "", owned_ids: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return self.scan_cursor_choices(hero=hero, owned_ids=owned_ids)["items"]


class HoverScanController:
    """Async background controller for F9 hover-scan mode."""

    def __init__(
        self,
        scanner: OcrScanner,
        on_tick: Callable[[], Coroutine[Any, Any, None]],
        on_status_change: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        self.scanner = scanner
        self.on_tick = on_tick
        self.on_status_change = on_status_change
        self.active: bool = False
        self._task: asyncio.Task[None] | None = None

    async def toggle(self) -> bool:
        if self.active:
            await self.stop()
        else:
            await self.start()
        return self.active

    async def start(self, duration_s: float = 20.0) -> None:
        if self.active:
            return
        self.active = True
        self._task = asyncio.create_task(self._loop(duration_s))
        await self.on_status_change()

    async def stop(self) -> None:
        self.active = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        await self.on_status_change()

    async def _loop(self, duration_s: float) -> None:
        deadline = time.monotonic() + duration_s
        try:
            while self.active and time.monotonic() < deadline:
                await self.on_tick()
                await asyncio.sleep(0.45)
        except asyncio.CancelledError:
            pass
        finally:
            self.active = False
            await self.on_status_change()
