"""Doorklikbare laag over het spelvenster die de beste keuzes markeert (HOME-195).

Draait als eigen proces naast de overlay en pollt ``/api/best``. De laag wordt met
Pillow als RGBA-beeld getekend (``render``) en met ``UpdateLayeredWindow`` (per-pixel
alpha) op een layered venster gezet (HOME-234): anti-aliased, afgerond, doorschijnend
en met schaduw, in de stijl van ``static/overlay.css``. Tk is alleen nog de host van
het venster en tekent zelf niets. De laag is alleen zichtbaar terwijl The Bazaar het
actieve venster is, pakt nooit de focus en laat alle muisklikken door naar het spel.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import urllib.request
from ctypes import wintypes
from functools import lru_cache
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .best_choice import ROW_Y, mark_rect
from .config import HOST, PORT
from .overlay import GAME_EXE_NAMES, _foreground_pid, _process_exe_name

POLL_MS = 400

# Kleurenpalet gelijk aan static/overlay.css
BG = "#0d1117"
SURFACE = "#161b24"
SURFACE_ALT = "#1d2431"
BORDER = "#2c3545"
TEXT = "#e8eef7"
MUTED = "#8e9cb2"
ACCENT = "#f0b34b"
GOOD = "#3fd17a"
WARN = "#f4a442"
BAD = "#f26d78"
INFO = "#63a8ff"
ACCENT_TEXT = "#181207"

COLORS = {"best": GOOD, "skip": MUTED, "stash": WARN}


def _game_client_rect() -> tuple[int, int, int, int] | None:
    """(x, y, breedte, hoogte) van het spelvenster als dat nu de focus heeft."""
    pid = _foreground_pid()
    if not pid or _process_exe_name(pid) not in GAME_EXE_NAMES:
        return None
    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    hwnd = user32.GetForegroundWindow()
    rect, origin = wintypes.RECT(), wintypes.POINT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    user32.ClientToScreen(hwnd, ctypes.byref(origin))
    if rect.right < 400 or rect.bottom < 300:
        return None
    return origin.x, origin.y, rect.right, rect.bottom


def _make_click_through(window_id: int) -> None:
    user32 = ctypes.WinDLL("user32")
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    hwnd = user32.GetParent(window_id) or window_id
    # LAYERED | TRANSPARENT | TOOLWINDOW (niet in de taakbalk) | NOACTIVATE
    extra = 0x00080000 | 0x00000020 | 0x00000080 | 0x08000000
    user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | extra)


def _fetch(url: str) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=0.5) as resp:
            return json.load(resp)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- rendering (Pillow)

SS = 3  # supersampling per vorm: anti-aliasing voor lijnen en afgeronde hoeken
_FONT_DIR = Path("C:/Windows/Fonts")
_SURFACE_A = 235  # ~92% dekking, zoals de kaartjes van de app
_FILL_A = 31  # ~12% tintvulling in een kader
_ARROW_A = 217  # ~85%


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


@lru_cache(maxsize=64)
def _font(px: int, bold: bool) -> Any:
    """Segoe UI Variable (variabele as) met terugval op Segoe UI / Segoe UI Semibold."""
    px = max(1, px)
    var = _FONT_DIR / "SegUIVar.ttf"
    if var.exists():
        try:
            font = ImageFont.truetype(str(var), px)
            names = [n.decode("ascii", "ignore") if isinstance(n, bytes) else n for n in font.get_variation_names()]
            want = "Semibold" if bold else "Regular"
            if want in names:
                font.set_variation_by_name(want)
                return font
        except (OSError, ValueError, AttributeError):
            pass
    for name in (("seguisb.ttf", "segoeuib.ttf") if bold else ("segoeui.ttf",)):
        try:
            return ImageFont.truetype(str(_FONT_DIR / name), px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(px)
    except TypeError:  # oudere Pillow zonder schaalbare standaardfont
        return ImageFont.load_default()


class _Tile:
    """Klein supersampled RGBA-vlak waarop één vorm getekend wordt; ``commit`` plaatst het op de laag."""

    def __init__(self, box: tuple[float, float, float, float], pad: int = 2) -> None:
        self.ox = math.floor(box[0]) - pad
        self.oy = math.floor(box[1]) - pad
        w = math.ceil(box[2]) + pad - self.ox
        h = math.ceil(box[3]) + pad - self.oy
        self.size = (max(1, w), max(1, h))
        self.img = Image.new("RGBA", (self.size[0] * SS, self.size[1] * SS), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.img)

    def p(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.ox) * SS, (y - self.oy) * SS

    def box(self, x1: float, y1: float, x2: float, y2: float) -> list[float]:
        return [*self.p(x1, y1), *self.p(x2, y2)]

    def commit(self, layer: Image.Image, shadow: int = 0, shadow_a: int = 110) -> None:
        img = self.img
        if shadow:
            alpha = img.getchannel("A").point(lambda v: v * shadow_a // 255)
            blur = alpha.filter(ImageFilter.GaussianBlur(shadow * SS * 0.6))
            sh = Image.new("RGBA", img.size, (0, 0, 0, 255))
            sh.putalpha(blur)
            full = Image.new("RGBA", img.size, (0, 0, 0, 0))
            full.alpha_composite(sh, (0, min(round(shadow * SS * 0.5), img.size[1] - 1)))
            full.alpha_composite(img)
            img = full
        small = img.resize(self.size, Image.LANCZOS)
        # Klem op de laag (alpha_composite accepteert geen negatieve offsets).
        lx, ly = max(0, self.ox), max(0, self.oy)
        rx, ry = min(layer.width, self.ox + self.size[0]), min(layer.height, self.oy + self.size[1])
        if rx <= lx or ry <= ly:
            return
        crop = small.crop((lx - self.ox, ly - self.oy, rx - self.ox, ry - self.oy))
        layer.alpha_composite(crop, (lx, ly))


class _Renderer:
    def __init__(self, marks: dict[str, Any], width: int, height: int) -> None:
        self.marks, self.w, self.h = marks, width, height
        self.layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        u = height / 1080
        self.u = u
        self.label_px = max(14, round(height / 76))
        self.title_px = round(self.label_px * 1.05)
        self.note_px = max(12, round(self.label_px * 0.85))
        self.margin = max(6, round(height / 180))
        self.gap = max(5, round(height / 240))
        self.stroke = max(2, round(2.5 * u))
        self.shadow = max(3, round(5 * u))
        self.placed: list[tuple[float, float, float, float]] = []
        self.obstacles: list[tuple[float, float]] = []

    # -- tekst
    def text_w(self, text: str, px: int, bold: bool, track: float = 0.0) -> float:
        f = _font(px * SS, bold)
        if not track:
            return f.getlength(text) / SS
        return sum(f.getlength(c) / SS + track for c in text) - track

    def draw_text(self, t: _Tile, x: float, cy: float, text: str, px: int, bold: bool,
                  fill: str, track: float = 0.0) -> None:
        """Tekst met linker rand ``x`` en verticaal midden ``cy`` (laagcoördinaten)."""
        f = _font(px * SS, bold)
        col = (*_rgb(fill), 255)
        if not track:
            t.d.text(t.p(x, cy), text, font=f, fill=col, anchor="lm")
            return
        cx = x
        for ch in text:
            t.d.text(t.p(cx, cy), ch, font=f, fill=col, anchor="lm")
            cx += f.getlength(ch) / SS + track

    # -- badge en pil
    def badge(self, cx: float, cy: float, n: int) -> None:
        d = round(self.label_px * 1.75)
        r = d / 2
        t = _Tile((cx - r, cy - r, cx + r, cy + r), pad=self.shadow * 2)
        t.d.ellipse(t.box(cx - r, cy - r, cx + r, cy + r), fill=(*_rgb(ACCENT), 255),
                    outline=(*_rgb(BG), 255), width=SS)
        txt = str(n)
        px = round(self.label_px * 0.95)
        tw = self.text_w(txt, px, True)
        self.draw_text(t, cx - tw / 2, cy, txt, px, True, ACCENT_TEXT)
        t.commit(self.layer, self.shadow, 90)

    def _clash(self, box: tuple[float, float, float, float]) -> bool:
        x1, y1, x2, y2 = box
        g = self.gap
        for px1, py1, px2, py2 in self.placed:
            if not (x2 + g <= px1 or x1 >= px2 + g or y2 + g <= py1 or y1 >= py2 + g):
                return True
        return any(x1 - 2 <= ox <= x2 + 2 and y1 - 2 <= oy <= y2 + 2 for ox, oy in self.obstacles)

    def _place(self, w: float, h: float, x: float, y: float, anchor: str) -> tuple[float, float, float, float]:
        x1 = x if "w" in anchor else x - w if "e" in anchor else x - w / 2
        y1 = y if "n" in anchor else y - h if "s" in anchor else y - h / 2
        m = self.margin
        x1 = min(max(x1, m), max(m, self.w - m - w))
        y1 = min(max(y1, m), max(m, self.h - m - h))
        step = h + self.gap
        base = y1
        first = -1 if "s" in anchor else 1  # labels onder een anker schuiven eerst omhoog
        for k in range(1, 9):
            if not self._clash((x1, y1, x1 + w, y1 + h)):
                break
            for sign in (first, -first):
                ny = min(max(base + sign * step * k, m), max(m, self.h - m - h))
                if not self._clash((x1, ny, x1 + w, ny + h)):
                    y1 = ny
                    break
            else:
                continue
            break
        return x1, y1, x1 + w, y1 + h

    def pill(self, x: float, y: float, text: str, anchor: str, color: str, *,
             text_color: str = TEXT, px: int | None = None, upper: bool = True, track: bool = True,
             bold: bool = True) -> tuple[float, float, float, float]:
        """Label als pil (radius 999px): --surface 92%, 1px rand in de toonkleur."""
        px = px or self.label_px
        text = text.upper() if upper else text
        tr_ = px * 0.06 if track and upper else 0.0
        padx, pady = round(px * 0.8), round(px * 0.42)
        tw = self.text_w(text, px, bold, tr_)
        w, h = tw + 2 * padx, px * 1.22 + 2 * pady - px * 0.22
        box = self._place(w, h, x, y, anchor)
        x1, y1, x2, y2 = box
        t = _Tile(box, pad=self.shadow * 2)
        t.d.rounded_rectangle(t.box(x1, y1, x2, y2), radius=h / 2 * SS,
                              fill=(*_rgb(SURFACE), _SURFACE_A), outline=(*_rgb(color), 255), width=SS)
        self.draw_text(t, x1 + padx, (y1 + y2) / 2, text, px, bold, text_color, tr_)
        t.commit(self.layer, self.shadow)
        self.placed.append(box)
        return box

    def card(self, cx: float, y: float, lines: list[tuple[str, int, bool, str]], color: str,
             maxw: float) -> tuple[float, float, float, float]:
        """Kaartje (radius 7px, --surface 92%, 1px --border) met kleurstreep links; plan-strook."""
        padx, pady = round(self.label_px * 0.7), round(self.label_px * 0.4)
        stripe = max(3, round(3 * self.u))
        gap = max(2, round(self.note_px * 0.25))
        wrapped: list[tuple[str, int, bool, str]] = []
        for text, px, bold, fill in lines:
            wrapped += [(ln, px, bold, fill) for ln in self._wrap(text, px, bold, maxw - 2 * padx - stripe)]
        tw = max(self.text_w(ln, px, b) for ln, px, b, _ in wrapped)
        w = tw + 2 * padx + stripe
        h = sum(px * 1.25 for _, px, _, _ in wrapped) + gap * (len(wrapped) - 1) + 2 * pady
        box = self._place(w, h, cx, y, "n")
        x1, y1, x2, y2 = box
        t = _Tile(box, pad=self.shadow * 2)
        r = round(7 * self.u) * SS
        t.d.rounded_rectangle(t.box(x1, y1, x2, y2), radius=r, fill=(*_rgb(SURFACE), _SURFACE_A),
                              outline=(*_rgb(BORDER), 255), width=SS)
        # kleurstreep, binnen de afronding geknipt
        mask = Image.new("L", t.img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(t.box(x1, y1, x2, y2), radius=r, fill=255)
        bar = Image.new("RGBA", t.img.size, (0, 0, 0, 0))
        ImageDraw.Draw(bar).rectangle(t.box(x1, y1, x1 + stripe, y2), fill=(*_rgb(color), 255))
        bar.putalpha(Image.composite(bar.getchannel("A"), Image.new("L", t.img.size, 0), mask))
        t.img.alpha_composite(bar)
        cy = y1 + pady
        for ln, px, bold, fill in wrapped:
            lh = px * 1.25
            lw = self.text_w(ln, px, bold)
            self.draw_text(t, x1 + stripe + padx + (tw - lw) / 2, cy + lh / 2, ln, px, bold, fill)
            cy += lh + gap
        t.commit(self.layer, self.shadow)
        self.placed.append(box)
        return box

    def _wrap(self, text: str, px: int, bold: bool, maxw: float) -> list[str]:
        out: list[str] = []
        cur = ""
        for word in text.split():
            trial = f"{cur} {word}".strip()
            if cur and self.text_w(trial, px, bold) > maxw:
                out.append(cur)
                cur = word
            else:
                cur = trial
        return out + [cur] if cur else out or [""]

    # -- kader
    def frame(self, frame: dict[str, Any]) -> tuple[float, float, float, float]:
        color = COLORS.get(frame.get("tone"), COLORS["best"])
        x1, y1, x2, y2 = mark_rect(frame, self.w, self.h)
        t = _Tile((x1, y1, x2, y2), pad=self.shadow * 2)
        rad = round(8 * self.u) * SS
        t.d.rounded_rectangle(t.box(x1, y1, x2, y2), radius=rad, fill=(*_rgb(color), _FILL_A),
                              outline=(*_rgb(color), 255), width=self.stroke * SS)
        t.commit(self.layer, self.shadow, 70)
        return x1, y1, x2, y2

    def frame_label(self, frame: dict[str, Any], rect: tuple[float, float, float, float]) -> None:
        color = COLORS.get(frame.get("tone"), COLORS["best"])
        x1, y1, x2, y2 = rect
        if frame.get("inside"):
            self.pill((x1 + x2) / 2, y2 - self.stroke - self.gap * 1.5, frame["text"], "s", color)
        else:
            self.pill((x1 + x2) / 2, y1 - self.gap * 1.5, frame["text"], "s", color)
        if frame.get("step"):
            r = self.label_px * 0.875
            self.badge(max(r + 2, x1 + r * 0.3), max(r + 2, y1 + r * 0.3), int(frame["step"]))

    # -- pijlen
    def _anchor_xy(self, end: dict[str, Any], other_x: float, idx: int) -> tuple[float, float, float]:
        """Middenpunt (x, y) en breedte van een uiteinde; stash = ankerpunt midden winkelrij."""
        if end.get("row") == "stash":
            y = (ROW_Y["shop"][0] + ROW_Y["shop"][1]) / 2 * self.h
            spread = (idx - 1) * SLOT_PITCH_FRAC * self.h * 0.7
            return min(max(other_x + spread, self.margin), self.w - self.margin), y, 0.0
        x1, y1, x2, y2 = mark_rect({**end, "row": "board"}, self.w, self.h)
        return (x1 + x2) / 2, (y1 + y2) / 2, x2 - x1

    def arrows(self, moves: list[dict[str, Any]]) -> None:
        board_top = ROW_Y["board"][0] * self.h
        # Bord→bord: grootste spanwijdte krijgt de hoogste boog, zodat bogen niet overlappen.
        b2b = [m for m in moves if m["from"].get("row") == "board" and m["to"].get("row") == "board"]
        b2b.sort(key=lambda m: abs(m["to"]["socket"] - m["from"]["socket"]))
        rank = {id(m): i for i, m in enumerate(b2b)}
        stash_i = 0
        for m in moves:
            color = COLORS.get(m.get("tone"), COLORS["best"])
            f, to = m["from"], m["to"]
            if id(m) in rank:
                x0, y0, _ = self._anchor_xy(f, 0, 0)
                x3, y3, _ = self._anchor_xy(to, 0, 0)
                apex = max(self.margin + self.label_px * 2, board_top - (22 + 30 * rank[id(m)]) * self.u
                           - abs(x3 - x0) * 0.04)
                lift = (min(y0, y3) - apex) / 0.75
                pts = _bezier((x0, y0), (x0, y0 - lift), (x3, y3 - lift), (x3, y3))
            else:
                stash_i += 1
                board_end = to if f.get("row") == "stash" else f
                bx, by, _ = self._anchor_xy(board_end, 0, 0)
                sx, sy, _ = self._anchor_xy({"row": "stash"}, bx, stash_i)
                if f.get("row") == "stash":
                    p0, p3 = (sx, sy), (bx, by)
                else:
                    p0, p3 = (bx, by), (sx, sy)
                mid = (p0[1] + p3[1]) / 2
                pts = _bezier(p0, (p0[0], mid), (p3[0], mid), p3)
            self._arrow(pts, color)
            self.obstacles += pts[::2]
            if m.get("step"):
                mx, my = pts[len(pts) // 2]
                self.badge(mx, my, int(m["step"]))

    def _arrow(self, pts: list[tuple[float, float]], color: str) -> None:
        thick = max(4.0, 5.0 * self.u)
        hl = thick * 3.2
        tip = pts[-1]
        # schacht stopt waar de pijlpunt begint
        shaft = list(pts)
        while len(shaft) > 2 and math.dist(shaft[-1], tip) < hl * 0.85:
            shaft.pop()
        ref = shaft[-1]
        ang = math.atan2(tip[1] - ref[1], tip[0] - ref[0])
        wing = thick * 1.7
        left = (tip[0] - hl * math.cos(ang) + wing * math.sin(ang), tip[1] - hl * math.sin(ang) - wing * math.cos(ang))
        right = (tip[0] - hl * math.cos(ang) - wing * math.sin(ang), tip[1] - hl * math.sin(ang) + wing * math.cos(ang))
        xs = [p[0] for p in pts] + [left[0], right[0]]
        ys = [p[1] for p in pts] + [left[1], right[1]]
        t = _Tile((min(xs) - thick, min(ys) - thick, max(xs) + thick, max(ys) + thick), pad=self.shadow * 2)
        col = (*_rgb(color), _ARROW_A)
        sp = [t.p(*p) for p in shaft]
        t.d.line(sp, fill=col, width=round(thick * SS), joint="curve")
        r = thick * SS / 2
        for cx, cy in (sp[0], sp[-1]):
            t.d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
        tri = [t.p(*tip), t.p(*left), t.p(*right)]
        t.d.polygon(tri, fill=col)
        t.d.line([*tri, tri[0]], fill=col, width=round(thick * SS * 0.5), joint="curve")
        for cx, cy in tri:
            rr = thick * SS * 0.25
            t.d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=col)
        t.commit(self.layer, self.shadow, 80)

    # -- strook en banner
    def plan(self, plan: dict[str, Any]) -> None:
        items = plan.get("items") or []
        rects = [mark_rect(i, self.w, self.h) for i in items]
        if rects:
            left, top = min(r[0] for r in rects), min(r[1] for r in rects)
        else:
            left, top, _, _ = mark_rect({"row": "plan", "socket": 0, "slots": 1, "grid": plan.get("grid")},
                                        self.w, self.h)
        title = self.pill(left, top, plan["title"], "nw", ACCENT, text_color=ACCENT, px=self.title_px)
        cards_top = title[3] + self.gap
        for item, (x1, _, x2, _) in zip(items, rects):
            name, _, note = item["text"].partition("\n")
            color = COLORS.get(item.get("tone"), MUTED)
            lines = [(name, self.label_px, True, TEXT)]
            if note:
                lines.append((note, self.note_px, False, color))
            box = self.card((x1 + x2) / 2, cards_top, lines, color, (x2 - x1) * 1.15)
            if item.get("step"):
                r = self.label_px * 0.875
                self.badge(box[0] + r * 0.3, box[1] + r * 0.3, int(item["step"]))

    def banner(self, lines: list[dict[str, Any]]) -> None:
        y = max(self.margin, round(self.h * 0.012))
        for line in lines:
            color = COLORS.get(line.get("tone"), COLORS["best"])
            box = self.pill(self.w / 2, y, line["text"], "n", color, upper=False, bold=True)
            y = box[3] + self.gap

    def run(self) -> Image.Image:
        m = self.marks
        rects = [(f, self.frame(f)) for f in m.get("frames", [])]
        if m.get("moves"):
            self.arrows(m["moves"])
        for f, r in rects:
            self.frame_label(f, r)
        if m.get("plan"):
            self.plan(m["plan"])
        self.banner(m.get("banner", []))
        return self.layer


SLOT_PITCH_FRAC = 0.0979  # = best_choice.SLOT_W


def _bezier(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float],
            p3: tuple[float, float], n: int = 48) -> list[tuple[float, float]]:
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def render(marks: dict[str, Any], width: int, height: int) -> Image.Image:
    """Tekent alle markeringen als RGBA-beeld (transparant waar niets staat); los van het venster."""
    return _Renderer(marks, width, height).run()


# ---------------------------------------------------------------- layered venster

ULW_ALPHA = 0x02


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


def _bgra_premultiplied(img: Image.Image) -> bytes:
    r, g, b, a = img.convert("RGBa").split()
    return Image.merge("RGBA", (b, g, r, a)).tobytes()


def _present(hwnd: int, img: Image.Image, x: int, y: int) -> bool:
    """Zet ``img`` met per-pixel alpha op het layered venster (UpdateLayeredWindow)."""
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = wintypes.HANDLE
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    gdi32.SelectObject.restype = wintypes.HANDLE
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
        wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
        ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL

    data = _bgra_premultiplied(img)
    bmi = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), img.width, -img.height, 1, 32, 0, len(data), 0, 0, 0, 0)
    screen = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(screen)
    bits = ctypes.c_void_p()
    bmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    ok = False
    if bmp and bits:
        ctypes.memmove(bits, data, len(data))
        old = gdi32.SelectObject(mem, bmp)
        ok = bool(user32.UpdateLayeredWindow(
            hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
            ctypes.byref(wintypes.SIZE(img.width, img.height)), mem, ctypes.byref(wintypes.POINT(0, 0)),
            0, ctypes.byref(_BLENDFUNCTION(0, 0, 255, 1)), ULW_ALPHA,
        ))
        gdi32.SelectObject(mem, old)
    if bmp:
        gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(None, screen)
    return ok


def _host_hwnd(window_id: int) -> int:
    user32 = ctypes.WinDLL("user32")
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    return user32.GetParent(window_id) or window_id


def run(host: str, port: int) -> int:
    if sys.platform != "win32":
        return 0
    import tkinter as tk

    # Fysieke pixels, zodat Tk en GetClientRect hetzelfde coördinatenstelsel gebruiken.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        ctypes.windll.user32.SetProcessDPIAware()

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    # Tk is alleen de host: geen canvas, geen -transparentcolor; het beeld komt via UpdateLayeredWindow.
    root.update_idletasks()
    _make_click_through(root.winfo_id())

    url = f"http://{host}:{port}/api/best"
    shown: list[Any] = [None]

    def tick() -> None:
        try:
            rect = _game_client_rect()
            marks = _fetch(url) if rect else None
            if not marks or not (marks.get("frames") or marks.get("banner") or marks.get("plan")):
                if shown[0] is not None:
                    root.withdraw()
                    shown[0] = None
            elif shown[0] != (rect, marks):
                x, y, width, height = rect
                root.geometry(f"{width}x{height}+{x}+{y}")
                if shown[0] is None:
                    root.deiconify()
                    root.update_idletasks()
                    _make_click_through(root.winfo_id())
                _present(_host_hwnd(root.winfo_id()), render(marks, width, height), x, y)
                shown[0] = (rect, marks)
        finally:
            root.after(POLL_MS, tick)

    tick()
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bazaar Helper spelmarkeringen")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    return run(args.host, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
