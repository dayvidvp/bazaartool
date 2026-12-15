"""Tests voor de markeringen op het spelscherm (HOME-195)."""

import unittest

from backend.best_choice import best_marks, mark_rect
from backend.i18n import set_language
from backend.marker_overlay import draw

SHOP_RECS = [
    {"template_id": "gone", "title": "Weg", "slots": 1, "verdict_level": "best"},
    {"template_id": "knife", "title": "Knife", "slots": 2, "verdict_level": "best"},
]


class TestBestChoice(unittest.TestCase):
    def setUp(self) -> None:
        set_language("nl")

    def test_shop_item_with_socket_gets_frame(self) -> None:
        state = {"offered_items": [{"template_id": "knife", "socket": 5}]}
        marks = best_marks(state, {"recommendations": SHOP_RECS})
        self.assertEqual(marks["banner"], [])
        self.assertEqual(
            marks["frames"],
            [{"row": "shop", "socket": 5, "slots": 2, "text": "BESTE ITEM", "tone": "best"}],
        )

    def test_without_socket_or_with_open_stash_only_banner(self) -> None:
        for state in (
            {"offered_items": [{"template_id": "knife", "socket": None}]},
            {"offered_items": [{"template_id": "knife", "socket": 5}], "stash_open": True},
        ):
            marks = best_marks(state, {"recommendations": SHOP_RECS})
            self.assertEqual(marks["frames"], [])
            self.assertEqual(marks["banner"][0]["text"], "BESTE ITEM: Knife")

    def test_opponent_skill_and_upgrade_target(self) -> None:
        state = {
            "offered_skills": [{"template_id": "sk"}],
            "offered_encounters": [{"template_id": "mob"}],
            "board": [{"instance_id": "itm_1", "socket": 0, "slots": 3}],
        }
        recs = {
            "skill_recommendations": [{"template_id": "sk", "title": "Rage", "verdict_level": "best"}],
            "encounter_recommendations": [
                {"template_id": "mob", "title": "Boar", "card_type": "CombatEncounter",
                 "win_rate": 0.82, "verdict_level": "best"}
            ],
            "upgrade_advice": {
                "active": True,
                "recommendations": [{"instance_id": "itm_1", "verdict_level": "strong"}],
            },
        }
        marks = best_marks(state, recs)
        self.assertEqual(
            [line["text"] for line in marks["banner"]],
            ["BESTE SKILL: Rage", "BESTE TEGENSTANDER: Boar · 82% winkans"],
        )
        self.assertEqual(marks["frames"][0]["row"], "board")

    def test_nothing_offered_gives_nothing(self) -> None:
        self.assertEqual(
            best_marks({}, {"recommendations": SHOP_RECS}), {"frames": [], "banner": []}
        )

    def test_board_plan_moves_stash_swaps_and_hides_when_done(self) -> None:
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 1}

        def planned(iid: str, start: int) -> dict:
            return {"instance_id": iid, "slot_start": start, "slots": 1, "title": iid}

        state = {"board": [owned("a", 0), owned("b", 1), owned("out", 2)], "stash": [owned("new", 0)]}
        opt = {"score_delta": 4.5, "recommended_board": [planned("a", 0), planned("new", 1), planned("b", 2)]}
        marks = best_marks(state, {"optimization": opt})
        self.assertEqual(marks["plan"]["title"], "BESTE BORD +4.5")
        self.assertEqual(
            [item["text"] for item in marks["plan"]["items"]],
            ["a\nblijft", "new\nuit stash", "b\nvan plek 2"],
        )
        self.assertEqual([(f["socket"], f["text"]) for f in marks["frames"]], [(2, "NAAR STASH")])

        done = {"board": [owned("a", 0), owned("new", 1), owned("b", 2)]}
        sold = {"board": [owned("a", 0)]}
        fighting = {**state, "phase": "CombatState"}
        for other in (done, sold, fighting):
            self.assertNotIn("plan", best_marks(other, {"optimization": opt}))

    def test_mark_rect_matches_measured_layout_1440p(self) -> None:
        # Gemeten op een 2560x1440-capture: socket 3 in de winkel begint op x≈1003.
        x1, y1, x2, y2 = mark_rect({"row": "shop", "socket": 3, "slots": 1}, 2560, 1440)
        self.assertAlmostEqual(x1, 1003, delta=6)
        self.assertAlmostEqual(x2 - x1, 141, delta=3)
        self.assertAlmostEqual(y1, 445, delta=6)
        self.assertAlmostEqual(y2, 720, delta=6)

    def test_start_board_is_centered_on_unlocked_slots(self) -> None:
        # HOME-226: sockets zijn absoluut; een 4-slots bord (sockets 3..6) staat in het midden.
        w, h = 2560, 1440
        x1, _, _, _ = mark_rect({"row": "board", "socket": 3, "slots": 1}, w, h)
        _, _, x2, _ = mark_rect({"row": "board", "socket": 6, "slots": 1}, w, h)
        self.assertAlmostEqual((x1 + x2) / 2, w / 2, delta=1)
        # Bord en winkel delen hetzelfde 10-raster.
        self.assertEqual(
            mark_rect({"row": "shop", "socket": 3, "slots": 1}, w, h)[::2],
            mark_rect({"row": "board", "socket": 3, "slots": 1, "grid": 10}, w, h)[::2],
        )

    def test_four_slot_board_plan_uses_absolute_sockets(self) -> None:
        # HOME-226: 4-slots bord = sockets 3..6; de optimizer geeft relatieve slots 0..3.
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 1}

        state = {"max_board_slots": 4,
                 "board": [owned("a", 3), owned("b", 4), owned("out", 5)],
                 "stash": [owned("new", 0)]}
        opt = {"score_delta": 2, "recommended_board": [
            {"instance_id": "a", "slot_start": 0, "slots": 1, "title": "a"},
            {"instance_id": "new", "slot_start": 1, "slots": 1, "title": "new"},
            {"instance_id": "b", "slot_start": 2, "slots": 1, "title": "b"},
        ]}
        marks = best_marks(state, {"optimization": opt})
        items = marks["plan"]["items"]
        self.assertEqual([i["socket"] for i in items], [3, 4, 5])
        self.assertEqual({i["grid"] for i in items}, {10})
        self.assertEqual(
            [i["text"] for i in items], ["a\nblijft", "new\nuit stash", "b\nvan plek 2"]
        )
        self.assertEqual([(f["socket"], f["grid"]) for f in marks["frames"]], [(5, 10)])
        # Klopt het bord al, dan verdwijnt de strook.
        done = {**state, "board": [owned("a", 3), owned("new", 4), owned("b", 5)], "stash": []}
        self.assertNotIn("plan", best_marks(done, {"optimization": opt}))

    def test_plan_boxes_hug_the_text(self) -> None:
        # HOME-203: geen vast zwart blok over de hele planrij, alleen een vlakje om de tekst.
        canvas = _FakeCanvas()
        marks = {"frames": [], "banner": [], "plan": {
            "title": "BESTE BORD +2", "grid": 4,
            "items": [{"row": "plan", "socket": 0, "slots": 1, "grid": 4, "text": "a\nblijft", "tone": "skip"}],
        }}
        draw(canvas, marks, 2560, 1440)
        rects = [c for kind, c, _ in canvas.items if kind == "rect"]
        self.assertEqual(len(rects), 2)
        row_h = round((0.778 - 0.718) * 1440)
        for x1, y1, x2, y2 in rects:
            self.assertLess(y2 - y1, row_h)
        # De titel staat links van het gecentreerde 4-slots bord, niet van slot 0 op het 10-raster.
        title_x = next(c[0] for kind, c, kw in canvas.items if kind == "text" and kw["text"].startswith("BESTE"))
        self.assertGreater(title_x, mark_rect({"row": "plan", "socket": 0, "slots": 1}, 2560, 1440)[0])


class _FakeCanvas:
    """Minimale Tk-canvas: bbox schat tekstmaat uit lettergrootte en regels."""

    def __init__(self) -> None:
        self.items: list[tuple[str, tuple, dict]] = []

    def delete(self, _tag: str) -> None:
        self.items.clear()

    def create_text(self, x, y, **kw):
        self.items.append(("text", (x, y), kw))
        return len(self.items) - 1

    def create_rectangle(self, x1, y1, x2, y2, **kw):
        self.items.append(("rect", (x1, y1, x2, y2), kw))
        return len(self.items) - 1

    def bbox(self, item):
        _, (x, y), kw = self.items[item]
        size = abs(kw["font"][1])
        lines = kw["text"].split("\n")
        w = max(len(line) for line in lines) * size * 0.6
        h = len(lines) * size * 1.3
        anchor = kw.get("anchor", "center")
        x1 = x - w if "e" in anchor else x if "w" in anchor else x - w / 2
        y1 = y if "n" in anchor else y - h if "s" in anchor else y - h / 2
        return round(x1), round(y1), round(x1 + w), round(y1 + h)

    def tag_lower(self, *_args) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
