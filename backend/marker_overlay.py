"""Doorklikbare laag over het spelvenster die de beste keuzes markeert (HOME-195).

Draait als eigen proces naast de overlay (Tk, stdlib) en pollt ``/api/best``.
De laag is alleen zichtbaar terwijl The Bazaar het actieve venster is, pakt nooit
de focus en laat alle muisklikken door naar het spel.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import sys
import urllib.request
from ctypes import wintypes
from typing import Any

from .best_choice import mark_rect
from .config import HOST, PORT
from .overlay import GAME_EXE_NAMES, _foreground_pid, _process_exe_name

POLL_MS = 400
TRANSPARENT = "#010203"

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

COLORS = {"best": GOOD, "skip": MUTED, "stash": WARN}
PANEL = SURFACE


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


def draw(canvas: Any, marks: dict[str, Any], width: int, height: int) -> None:
    canvas.delete("all")

    title_px = max(13, round(height / 88))
    label_px = max(11, round(height / 100))
    note_px = max(10, round(height / 120))
    font_title = ("Segoe UI Semibold", -title_px)
    font_label = ("Segoe UI", -label_px)
    font_item = ("Segoe UI Semibold", -label_px)
    font_note = ("Segoe UI", -note_px)

    margin = max(6, height // 180)
    gap = max(5, height // 240)
    stripe_w = 3
    pad_x = max(8, round(label_px * 0.65))
    pad_y = max(4, round(label_px * 0.35))
    line_gap = max(3, round(note_px * 0.25))
    placed: list[tuple[float, float, float, float]] = []

    def overlaps(box: tuple[float, float, float, float]) -> tuple[float, float, float, float] | None:
        x1, y1, x2, y2 = box
        for px1, py1, px2, py2 in placed:
            if not (x2 + gap <= px1 or x1 >= px2 + gap or y2 + gap <= py1 or y1 >= py2 + gap):
                return px1, py1, px2, py2
        return None

    def pill(
        x: float,
        y: float,
        lines: list[tuple[str, tuple[str, int], str, dict[str, Any]]],
        accent: str,
        anchor: str,
    ) -> tuple[float, float, float, float]:
        """Rustig kaartje in --surface/--border met gekleurde linker accentstreep."""
        text_ids: list[Any] = []
        ux1 = uy1 = float("inf")
        ux2 = uy2 = float("-inf")
        cur_y = 0.0
        for text, fnt, fill, opts in lines:
            tid = canvas.create_text(0, cur_y, text=text, fill=fill, font=fnt, anchor="n", **opts)
            tx1, ty1, tx2, ty2 = canvas.bbox(tid)
            text_ids.append(tid)
            ux1, uy1 = min(ux1, tx1), min(uy1, ty1)
            ux2, uy2 = max(ux2, tx2), max(uy2, ty2)
            cur_y = ty2 + line_gap

        orig_x1 = ux1 - stripe_w - pad_x - 1
        orig_y1 = uy1 - pad_y
        orig_x2 = ux2 + pad_x
        orig_y2 = uy2 + pad_y

        back = canvas.create_rectangle(
            orig_x1, orig_y1, orig_x2, orig_y2, fill=SURFACE, outline=BORDER, width=1
        )
        stripe = canvas.create_rectangle(
            orig_x1 + 1, orig_y1 + 1, orig_x1 + 1 + stripe_w, orig_y2 - 1, fill=accent, outline=""
        )
        canvas.tag_lower(stripe, text_ids[0])
        canvas.tag_lower(back, stripe)
        items = [back, stripe, *text_ids]

        bw, bh = orig_x2 - orig_x1, orig_y2 - orig_y1
        tx1 = x if "w" in anchor else x - bw if "e" in anchor else x - bw / 2
        ty1 = y if "n" in anchor else y - bh if "s" in anchor else y - bh / 2
        dx, dy = tx1 - orig_x1, ty1 - orig_y1

        # Binnen het venster houden.
        bx1, by1, bx2, by2 = orig_x1 + dx, orig_y1 + dy, orig_x2 + dx, orig_y2 + dy
        if bx1 < margin:
            dx += margin - bx1
        elif bx2 > width - margin:
            dx += (width - margin) - bx2
        if by1 < margin:
            dy += margin - by1
        elif by2 > height - margin:
            dy += (height - margin) - by2

        # Overlap met eerdere labels vermijden door verticaal te schuiven.
        nudge_up = "s" in anchor
        flipped = False
        for _ in range(8):
            box = (orig_x1 + dx, orig_y1 + dy, orig_x2 + dx, orig_y2 + dy)
            hit = overlaps(box)
            if hit is None:
                break
            shift = (hit[1] - gap) - box[3] if nudge_up else (hit[3] + gap) - box[1]
            new_y1, new_y2 = box[1] + shift, box[3] + shift
            if new_y1 < margin or new_y2 > height - margin:
                if flipped:
                    break
                nudge_up = not nudge_up
                flipped = True
                continue
            dy += shift

        # Definitief binnen het venster klemmen.
        by1, by2 = orig_y1 + dy, orig_y2 + dy
        if by1 < margin:
            dy += margin - by1
        elif by2 > height - margin:
            dy += (height - margin) - by2

        mdx, mdy = round(dx), round(dy)
        if mdx or mdy:
            for iid in items:
                canvas.move(iid, mdx, mdy)
        final_box = (orig_x1 + mdx, orig_y1 + mdy, orig_x2 + mdx, orig_y2 + mdy)
        placed.append(final_box)
        return final_box

    def frame_box(x1: float, y1: float, x2: float, y2: float, color: str) -> None:
        """Rustig kaartkader met subtiele basislijn en dikkere afgeronde hoekmarkeringen."""
        canvas.create_rectangle(x1, y1, x2, y2, outline=BORDER, width=1)
        thick = max(3, round(height / 360))
        arm = max(14, min(round(min(x2 - x1, y2 - y1) * 0.18), 28))
        line_opts = {"fill": color, "width": thick, "capstyle": "round", "joinstyle": "round"}
        canvas.create_line(x1, y1 + arm, x1, y1, x1 + arm, y1, **line_opts)
        canvas.create_line(x2 - arm, y1, x2, y1, x2, y1 + arm, **line_opts)
        canvas.create_line(x1, y2 - arm, x1, y2, x1 + arm, y2, **line_opts)
        canvas.create_line(x2 - arm, y2, x2, y2, x2, y2 - arm, **line_opts)

    for frame in marks.get("frames", []):
        color = COLORS.get(frame.get("tone"), COLORS["best"])
        x1, y1, x2, y2 = mark_rect(frame, width, height)
        frame_box(x1, y1, x2, y2, color)
        label_y = y2 - max(10, height // 96) if frame.get("inside") else y1 - max(6, height // 180)
        pill((x1 + x2) / 2, label_y, [(frame["text"], font_label, TEXT, {})], color, "s")

    plan = marks.get("plan")
    if plan:
        plan_items = plan.get("items") or []
        rects = [mark_rect(item, width, height) for item in plan_items]
        if rects:
            strip_left = min(r[0] for r in rects)
            strip_top = min(r[1] for r in rects)
        else:
            strip_left, strip_top, _, _ = mark_rect(
                {"row": "plan", "socket": 0, "slots": 1, "grid": plan.get("grid")}, width, height
            )
        title_box = pill(
            strip_left, strip_top, [(plan["title"], font_title, ACCENT, {})], ACCENT, "nw"
        )
        cards_top = title_box[3] + gap
        slot_pad = max(4, height // 300)
        for item, (x1, _, x2, _) in zip(plan_items, rects):
            name, _, note = item["text"].partition("\n")
            tone_color = COLORS.get(item.get("tone"), MUTED)
            max_w = max(40, (x2 - x1) - 2 * slot_pad - stripe_w - 2 * pad_x - 2)
            text_opts = {"width": max_w, "justify": "center"}
            lines: list[tuple[str, tuple[str, int], str, dict[str, Any]]] = [
                (name, font_item, TEXT, text_opts)
            ]
            if note:
                lines.append((note, font_note, tone_color, text_opts))
            pill((x1 + x2) / 2, cards_top, lines, tone_color, "n")

    y = max(margin, round(height * 0.012))
    for line in marks.get("banner", []):
        color = COLORS.get(line.get("tone"), COLORS["best"])
        box = pill(width / 2, y, [(line["text"], font_label, TEXT, {})], color, "n")
        y = box[3] + gap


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
    root.attributes("-transparentcolor", TRANSPARENT)
    canvas = tk.Canvas(root, bg=TRANSPARENT, highlightthickness=0)
    canvas.pack(fill="both", expand=True)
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
                draw(canvas, marks, width, height)
                if shown[0] is None:
                    root.deiconify()
                    _make_click_through(root.winfo_id())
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
