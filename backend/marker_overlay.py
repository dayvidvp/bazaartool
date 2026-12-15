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
COLORS = {"best": "#3fe07a", "skip": "#9aa4b2", "stash": "#ffb347"}
PANEL = "#0d1117"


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
    font = ("Segoe UI Semibold", -max(11, height // 80))
    small = ("Segoe UI Semibold", -max(9, height // 120))

    def label(x: float, y: float, text: str, color: str, anchor: str, **opts: Any) -> int:
        """Tekst met een strak, dun omrand vlakje er net omheen (geen vaste blokken)."""
        item = canvas.create_text(
            x, y, text=text, fill=color, font=opts.pop("font", font), anchor=anchor, **opts
        )
        x1, y1, x2, y2 = canvas.bbox(item)
        back = canvas.create_rectangle(x1 - 4, y1 - 1, x2 + 4, y2 + 1, fill=PANEL, outline=color, width=1)
        canvas.tag_lower(back, item)
        return y2 + 1

    for frame in marks.get("frames", []):
        color = COLORS.get(frame.get("tone"), COLORS["best"])
        x1, y1, x2, y2 = mark_rect(frame, width, height)
        canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=max(2, height // 480))
        if frame.get("inside"):
            label((x1 + x2) / 2, y2 - height // 90, frame["text"], color, "s")
        else:
            label((x1 + x2) / 2, y1 - height // 180, f"★ {frame['text']}", color, "s")

    plan = marks.get("plan")
    if plan:
        for item in plan["items"]:
            x1, y1, x2, _ = mark_rect(item, width, height)
            label(
                (x1 + x2) / 2, y1 + height // 360, item["text"], COLORS[item["tone"]], "n",
                font=small, width=x2 - x1 - 12, justify="center",
            )
        x1, y1, _, _ = mark_rect(
            {"row": "plan", "socket": min((i["socket"] for i in plan["items"]), default=0), "slots": 1,
             "grid": plan.get("grid")}, width, height
        )
        label(x1 - 8, y1 + height // 360, plan["title"], COLORS["best"], "ne", font=small)

    y = height * 0.008
    for line in marks.get("banner", []):
        y = label(width / 2, y, f"★ {line['text']}", COLORS.get(line.get("tone"), COLORS["best"]), "n") + 4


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
