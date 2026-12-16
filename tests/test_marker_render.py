"""Tests voor de Pillow-renderer van de spelmarkeringen (HOME-234); zonder venster."""

import os
import unittest

from backend.best_choice import ROW_Y, mark_rect
from backend.marker_overlay import ACCENT, COLORS, _rgb, render


def board(socket: int, slots: int = 2, grid: int = 10) -> dict:
    return {"row": "board", "socket": socket, "slots": slots, "grid": grid}


MARKS = {
    "frames": [
        {"row": "shop", "socket": 1, "slots": 2, "grid": 10, "tone": "best", "text": "Beste keuze: Knife"},
        {"row": "board", "socket": 3, "slots": 2, "grid": 10, "tone": "best", "inside": True,
         "text": "Naar plek 3", "step": 2},
        {"row": "board", "socket": 6, "slots": 1, "grid": 10, "tone": "stash", "inside": True,
         "text": "Naar stash", "step": 1},
        {"row": "board", "socket": 8, "slots": 1, "grid": 10, "tone": "skip", "inside": True, "text": "Overslaan"},
    ],
    "banner": [{"text": "Run: Dooley", "tone": "best"}],
    "plan": {"title": "Beste bord +12", "grid": 10, "items": [
        {"row": "plan", "socket": 3, "slots": 1, "grid": 10, "tone": "best", "text": "Caracal\nvan plek 1", "step": 2},
        {"row": "plan", "socket": 4, "slots": 1, "grid": 10, "tone": "skip", "text": "Knife\nblijft"},
    ]},
    "moves": [
        {"step": 1, "title": "A", "tone": "stash", "from": board(6, 1), "to": {"row": "stash"}},
        {"step": 2, "title": "B", "tone": "best", "from": board(3), "to": board(0)},
        {"step": 3, "title": "C", "tone": "best", "from": {"row": "stash"}, "to": board(8, 1)},
    ],
}


def has_color(img, box, color, tol=30) -> bool:
    """Komt de (volledig dekkende) kleur ergens in ``box`` voor?"""
    x1, y1, x2, y2 = (max(0, int(v)) for v in box)
    want = _rgb(color)
    c = img.crop((x1, y1, x2, y2))
    px = c.get_flattened_data() if hasattr(c, "get_flattened_data") else c.getdata()
    return any(p[3] >= 200 and all(abs(p[i] - want[i]) <= tol for i in range(3)) for p in px)


class TestMarkerRender(unittest.TestCase):
    W, H = 2560, 1440

    def test_size_and_transparent_background(self) -> None:
        img = render(MARKS, self.W, self.H)
        self.assertEqual(img.size, (self.W, self.H))
        self.assertEqual(img.mode, "RGBA")
        for xy in ((0, 0), (self.W - 1, 0), (0, self.H - 1), (self.W - 1, self.H - 1), (self.W // 2, self.H - 2)):
            self.assertEqual(img.getpixel(xy)[3], 0)
        self.assertEqual(render({"frames": [], "banner": []}, 800, 600).getbbox(), None)

    def test_frames_have_tone_colored_border(self) -> None:
        img = render(MARKS, self.W, self.H)
        for frame in MARKS["frames"]:
            x1, y1, x2, y2 = mark_rect(frame, self.W, self.H)
            mid = (y1 + y2) // 2
            edge = (x1, mid - 3, x1 + 4, mid + 3)  # linker rand, buiten de pillen en pijlen
            self.assertTrue(has_color(img, edge, COLORS[frame["tone"]]), frame["text"])
            # lichte tintvulling binnenin, niet dekkend
            _, _, _, a = img.getpixel((x1 + 10, mid))
            self.assertTrue(0 < a < 250 or has_color(img, (x1 + 8, mid - 2, x1 + 14, mid + 2), COLORS[frame["tone"]]))

    def test_arrow_drawn_between_two_sockets(self) -> None:
        marks = {"frames": [], "banner": [], "moves": [
            {"step": 1, "title": "B", "tone": "best", "from": board(1, 1), "to": board(7, 1)}]}
        img = render(marks, self.W, self.H)
        a = mark_rect(board(1, 1), self.W, self.H)
        b = mark_rect(board(7, 1), self.W, self.H)
        top = ROW_Y["board"][0] * self.H
        ax, bx = (a[0] + a[2]) / 2, (b[0] + b[2]) / 2
        # Boog boven de bordrij, halverwege tussen de sockets; niets onder de bordrij.
        arc = (ax + (bx - ax) * 0.4, 0, ax + (bx - ax) * 0.6, top)
        self.assertTrue(has_color(img, arc, COLORS["best"]))
        self.assertIsNone(img.crop((0, int(ROW_Y["board"][1] * self.H) + 40, self.W, self.H)).getbbox())
        # De pijl begint en eindigt bij de sockets.
        for x in (ax, bx):
            self.assertIsNotNone(img.crop((int(x) - 30, int(top), int(x) + 30, int(top) + 200)).getbbox())

    def test_step_badge_uses_accent(self) -> None:
        img = render(MARKS, self.W, self.H)
        x1, y1, _, _ = mark_rect(MARKS["frames"][1], self.W, self.H)
        self.assertTrue(has_color(img, (x1 - 5, y1 - 5, x1 + 50, y1 + 50), ACCENT))

    def test_everything_inside_image_for_various_sizes(self) -> None:
        for w, h in ((1920, 1080), (2560, 1440), (3840, 2160)):
            img = render(MARKS, w, h)
            self.assertEqual(img.size, (w, h))
            self.assertIsNotNone(img.getbbox())

    def test_stash_arrows_both_directions(self) -> None:
        for frm, to in (({"row": "stash"}, board(4, 1)), (board(4, 1), {"row": "stash"})):
            marks = {"frames": [], "banner": [], "moves": [
                {"step": 1, "title": "x", "tone": "stash", "from": frm, "to": to}]}
            img = render(marks, self.W, self.H)
            x1, _, x2, _ = mark_rect(board(4, 1), self.W, self.H)
            shop_mid = int((ROW_Y["shop"][0] + ROW_Y["shop"][1]) / 2 * self.H)
            self.assertIsNotNone(img.crop((0, shop_mid - 20, self.W, shop_mid + 20)).getbbox())

    def test_writes_samples_when_requested(self) -> None:
        out = os.environ.get("MARKER_SAMPLE_DIR")
        if not out:
            self.skipTest("MARKER_SAMPLE_DIR niet gezet")
        from PIL import Image
        os.makedirs(out, exist_ok=True)
        for w, h in ((1920, 1080), (2560, 1440)):
            bg = Image.new("RGBA", (w, h), (46, 52, 44, 255))
            bg.alpha_composite(render(MARKS, w, h))
            bg.convert("RGB").save(os.path.join(out, f"markeringen_{h}p.png"))


if __name__ == "__main__":
    unittest.main()
