"""Tests voor de markeringen op het spelscherm (HOME-195)."""

import unittest

from backend.best_choice import best_marks, mark_rect
from backend.i18n import set_language
from backend.marker_overlay import ACCENT, BORDER, COLORS, SURFACE, TEXT, draw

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
            best_marks({}, {"recommendations": SHOP_RECS}),
            {"frames": [], "banner": [], "moves": []},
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
        self.assertEqual(
            [i.get("step") for i in marks["plan"]["items"]], [None, 2, 3]
        )
        self.assertEqual(
            [(f["socket"], f["text"], f["tone"], f["step"]) for f in marks["frames"]],
            [(2, "NAAR STASH", "stash", 1), (1, "NAAR PLEK 3", "best", 3)],
        )
        self.assertEqual(
            marks["moves"],
            [
                {"step": 1, "title": "out", "tone": "stash",
                 "from": {"row": "board", "socket": 2, "slots": 1, "grid": 10},
                 "to": {"row": "stash"}},
                {"step": 2, "title": "new", "tone": "stash",
                 "from": {"row": "stash"},
                 "to": {"row": "board", "socket": 1, "slots": 1, "grid": 10}},
                {"step": 3, "title": "b", "tone": "best",
                 "from": {"row": "board", "socket": 1, "slots": 1, "grid": 10},
                 "to": {"row": "board", "socket": 2, "slots": 1, "grid": 10}},
            ],
        )

        done = {"board": [owned("a", 0), owned("new", 1), owned("b", 2)]}
        sold = {"board": [owned("a", 0)]}
        fighting = {**state, "phase": "CombatState"}
        for other in (done, sold, fighting):
            other_marks = best_marks(other, {"optimization": opt})
            self.assertNotIn("plan", other_marks)
            self.assertEqual(other_marks["moves"], [])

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
        self.assertEqual([i.get("step") for i in items], [None, 2, 3])
        self.assertEqual(
            [(f["socket"], f["grid"], f["text"], f["step"]) for f in marks["frames"]],
            [(5, 10, "NAAR STASH", 1), (4, 10, "NAAR PLEK 3", 3)],
        )
        self.assertEqual(
            [(m["step"], m["title"], m["from"], m["to"]) for m in marks["moves"]],
            [
                (1, "out", {"row": "board", "socket": 5, "slots": 1, "grid": 10},
                 {"row": "stash"}),
                (2, "new", {"row": "stash"},
                 {"row": "board", "socket": 4, "slots": 1, "grid": 10}),
                (3, "b", {"row": "board", "socket": 4, "slots": 1, "grid": 10},
                 {"row": "board", "socket": 5, "slots": 1, "grid": 10}),
            ],
        )
        # Klopt het bord al, dan verdwijnt de strook.
        done = {**state, "board": [owned("a", 3), owned("new", 4), owned("b", 5)], "stash": []}
        done_marks = best_marks(done, {"optimization": opt})
        self.assertNotIn("plan", done_marks)
        self.assertEqual(done_marks["moves"], [])

    def test_swap_two_items_marks_current_sockets_and_moves(self) -> None:
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 1, "title": iid}

        state = {"board": [owned("a", 0), owned("b", 1)]}
        opt = {"score_delta": 1, "recommended_board": [
            {"instance_id": "a", "slot_start": 1, "slots": 1, "title": "a"},
            {"instance_id": "b", "slot_start": 0, "slots": 1, "title": "b"},
        ]}
        marks = best_marks(state, {"optimization": opt})
        # Stap 1 = b naar plek 1, stap 2 = a naar plek 2 (links -> rechts op doelsocket).
        self.assertEqual(
            [(f["socket"], f["text"], f["tone"], f["step"]) for f in marks["frames"]],
            [(1, "NAAR PLEK 1", "best", 1), (0, "NAAR PLEK 2", "best", 2)],
        )
        self.assertEqual([i.get("step") for i in marks["plan"]["items"]], [2, 1])
        self.assertEqual(
            [(m["step"], m["title"], m["from"], m["to"]) for m in marks["moves"]],
            [
                (1, "b", {"row": "board", "socket": 1, "slots": 1, "grid": 10},
                 {"row": "board", "socket": 0, "slots": 1, "grid": 10}),
                (2, "a", {"row": "board", "socket": 0, "slots": 1, "grid": 10},
                 {"row": "board", "socket": 1, "slots": 1, "grid": 10}),
            ],
        )
        set_language("en")
        marks_en = best_marks(state, {"optimization": opt})
        self.assertEqual(marks_en["plan"]["title"], "BEST BOARD +1")
        self.assertEqual(
            [(f["socket"], f["text"]) for f in marks_en["frames"]],
            [(1, "TO SLOT 1"), (0, "TO SLOT 2")],
        )
        self.assertEqual(
            [i["text"] for i in marks_en["plan"]["items"]],
            ["a\nfrom slot 1", "b\nfrom slot 2"],
        )

    def test_stash_item_gets_move_without_board_frame(self) -> None:
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 1, "title": iid}

        state = {"board": [owned("a", 0)], "stash": [owned("new", 0)]}
        opt = {"score_delta": 2, "recommended_board": [
            {"instance_id": "a", "slot_start": 0, "slots": 1, "title": "a"},
            {"instance_id": "new", "slot_start": 1, "slots": 1, "title": "new"},
        ]}
        marks = best_marks(state, {"optimization": opt})
        self.assertEqual(marks["frames"], [])
        self.assertEqual(
            [(i["text"], i.get("step")) for i in marks["plan"]["items"]],
            [("a\nblijft", None), ("new\nuit stash", 1)],
        )
        self.assertEqual(
            marks["moves"],
            [{"step": 1, "title": "new", "tone": "stash", "from": {"row": "stash"},
              "to": {"row": "board", "socket": 1, "slots": 1, "grid": 10}}],
        )
        set_language("en")
        marks_en = best_marks(state, {"optimization": opt})
        self.assertEqual(
            [i["text"] for i in marks_en["plan"]["items"]],
            ["a\nstays", "new\nfrom stash"],
        )

    def test_item_to_stash_gets_step_on_frame_and_move(self) -> None:
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 2, "title": iid}

        state = {"board": [owned("a", 0), owned("out", 2)]}
        opt = {"score_delta": 1, "recommended_board": [
            {"instance_id": "a", "slot_start": 0, "slots": 1, "title": "a"},
        ]}
        marks = best_marks(state, {"optimization": opt})
        self.assertEqual(
            marks["frames"],
            [{"row": "board", "socket": 2, "slots": 2, "grid": 10, "text": "NAAR STASH",
              "tone": "stash", "inside": True, "step": 1}],
        )
        self.assertEqual(
            marks["moves"],
            [{"step": 1, "title": "out", "tone": "stash",
              "from": {"row": "board", "socket": 2, "slots": 2, "grid": 10},
              "to": {"row": "stash"}}],
        )
        self.assertEqual([i.get("step") for i in marks["plan"]["items"]], [None])
        set_language("en")
        self.assertEqual(
            best_marks(state, {"optimization": opt})["frames"][0]["text"], "TO STASH"
        )

    def test_six_slot_board_uses_relative_slot_numbers_with_absolute_sockets(self) -> None:
        # HOME-226: 6-slots bord = sockets 2..7 (offset 2).
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 1, "title": iid}

        state = {"max_board_slots": 6,
                 "board": [owned("a", 2), owned("b", 3), owned("c", 4)]}
        opt = {"score_delta": 1, "recommended_board": [
            {"instance_id": "c", "slot_start": 0, "slots": 1, "title": "c"},
            {"instance_id": "a", "slot_start": 1, "slots": 1, "title": "a"},
            {"instance_id": "b", "slot_start": 2, "slots": 1, "title": "b"},
        ]}
        marks = best_marks(state, {"optimization": opt})
        self.assertEqual(
            [(f["socket"], f["text"], f["step"]) for f in marks["frames"]],
            [(4, "NAAR PLEK 1", 1), (2, "NAAR PLEK 2", 2), (3, "NAAR PLEK 3", 3)],
        )
        self.assertEqual(
            [i["text"] for i in marks["plan"]["items"]],
            ["c\nvan plek 3", "a\nvan plek 1", "b\nvan plek 2"],
        )
        self.assertEqual(
            [(m["step"], m["title"], m["from"]["socket"], m["to"]["socket"])
             for m in marks["moves"]],
            [(1, "c", 4, 2), (2, "a", 2, 3), (3, "b", 3, 4)],
        )
        grids = {m["from"]["grid"] for m in marks["moves"]} | {
            m["to"]["grid"] for m in marks["moves"]
        }
        self.assertEqual(grids, {10})

    def test_step_order_stash_then_from_stash_then_board_left_to_right(self) -> None:
        def owned(iid: str, socket: int) -> dict:
            return {"instance_id": iid, "socket": socket, "slots": 1, "title": iid}

        state = {
            "board": [owned("a", 0), owned("b", 1), owned("old", 2),
                      owned("x", 3), owned("y", 4)],
            "stash": [owned("n1", 0), owned("n2", 0)],
        }
        opt = {"score_delta": 3, "recommended_board": [
            {"instance_id": "a", "slot_start": 0, "slots": 1, "title": "a"},
            {"instance_id": "y", "slot_start": 1, "slots": 1, "title": "y"},
            {"instance_id": "n2", "slot_start": 2, "slots": 1, "title": "n2"},
            {"instance_id": "b", "slot_start": 3, "slots": 1, "title": "b"},
            {"instance_id": "n1", "slot_start": 4, "slots": 1, "title": "n1"},
        ]}
        marks = best_marks(state, {"optimization": opt})
        # Stappen: old(2), x(3) -> stash; n2(plek 3), n1(plek 5) uit stash;
        # daarna y(plek 2) en b(plek 4) van links naar rechts op doelsocket.
        self.assertEqual(
            [(m["step"], m["title"], m["from"]["row"], m["to"]["row"])
             for m in marks["moves"]],
            [(1, "old", "board", "stash"), (2, "x", "board", "stash"),
             (3, "n2", "stash", "board"), (4, "n1", "stash", "board"),
             (5, "y", "board", "board"), (6, "b", "board", "board")],
        )
        # Zelfde stapnummer op kader, move en plan-item.
        self.assertEqual(
            [(f["socket"], f["text"], f["step"]) for f in marks["frames"]],
            [(2, "NAAR STASH", 1), (3, "NAAR STASH", 2),
             (4, "NAAR PLEK 2", 5), (1, "NAAR PLEK 4", 6)],
        )
        self.assertEqual(
            [(i["text"].split("\n")[0], i.get("step")) for i in marks["plan"]["items"]],
            [("a", None), ("y", 5), ("n2", 3), ("b", 6), ("n1", 4)],
        )
        self.assertEqual(marks["moves"][4]["from"]["socket"], 4)
        self.assertEqual(marks["moves"][4]["to"]["socket"], 1)
        self.assertEqual(marks["moves"][5]["from"]["socket"], 1)
        self.assertEqual(marks["moves"][5]["to"]["socket"], 3)
        set_language("en")
        marks_en = best_marks(state, {"optimization": opt})
        self.assertEqual(
            [f["text"] for f in marks_en["frames"]],
            ["TO STASH", "TO STASH", "TO SLOT 2", "TO SLOT 4"],
        )

    def test_plan_boxes_hug_the_text(self) -> None:
        # HOME-203 / HOME-227: geen vast blok over de hele planrij, alleen rustige kaartjes om de tekst.
        canvas = _FakeCanvas()
        marks = {"frames": [], "banner": [], "plan": {
            "title": "BESTE BORD +2", "grid": 4,
            "items": [{"row": "plan", "socket": 0, "slots": 1, "grid": 4, "text": "a\nblijft", "tone": "skip"}],
        }}
        draw(canvas, marks, 2560, 1440)
        cards = [c for kind, c, kw in canvas.items if kind == "rect" and kw.get("fill") == SURFACE]
        self.assertEqual(len(cards), 2)
        row_h = round((0.778 - 0.718) * 1440)
        for x1, y1, x2, y2 in cards:
            self.assertLess(y2 - y1, row_h)
        # De titel is links uitgelijnd met de strook (kopje erboven), niet met slot 0 op het 10-raster.
        title_box = cards[0]
        slot_x1 = mark_rect({"row": "plan", "socket": 0, "slots": 1, "grid": 4}, 2560, 1440)[0]
        self.assertAlmostEqual(title_box[0], slot_x1, delta=1)
        self.assertGreater(title_box[0], mark_rect({"row": "plan", "socket": 0, "slots": 1}, 2560, 1440)[0])

    def test_draw_restyle_palette_typography_and_no_stars(self) -> None:
        canvas = _FakeCanvas()
        marks = {
            "frames": [
                {"row": "shop", "socket": 4, "slots": 2, "text": "BESTE ITEM", "tone": "best"},
                {"row": "board", "socket": 5, "slots": 1, "grid": 10, "text": "NAAR STASH",
                 "tone": "stash", "inside": True},
            ],
            "banner": [{"text": "BESTE SKILL: Rage", "tone": "best"}],
            "plan": {
                "title": "BESTE BORD +38.4",
                "grid": 10,
                "items": [
                    {"row": "plan", "socket": 3, "slots": 1, "grid": 10, "text": "Caracal\nblijft", "tone": "skip"},
                    {"row": "plan", "socket": 4, "slots": 1, "grid": 10, "text": "Axe\nvan plek 1", "tone": "best"},
                    {"row": "plan", "socket": 5, "slots": 1, "grid": 10, "text": "Squirrel\nuit stash", "tone": "stash"},
                ],
            },
        }
        draw(canvas, marks, 2560, 1440)

        texts = [kw for kind, _, kw in canvas.items if kind == "text"]
        # Geen ster-prefixen meer.
        for kw in texts:
            self.assertNotIn("★", kw["text"])

        # Alle labels gebruiken --surface + --border (geen felgekleurde rand om tekst).
        pills = [(c, kw) for kind, c, kw in canvas.items if kind == "rect" and kw.get("fill") == SURFACE]
        self.assertEqual(len(pills), 7)  # 2 frames + 1 plan-titel + 3 plan-items + 1 banner
        for _, kw in pills:
            self.assertEqual(kw["outline"], BORDER)

        # Itemkaders gebruiken hoekmarkeringen (4 lijnen per kader).
        corners = [kw for kind, _, kw in canvas.items if kind == "line"]
        self.assertEqual(len(corners), 8)
        self.assertEqual({kw["fill"] for kw in corners}, {COLORS["best"], COLORS["stash"]})

        # Consistente lettergrootte-schaal: titel > label/item > notitie.
        by_text = {kw["text"]: kw for kw in texts}
        self.assertEqual(by_text["BESTE BORD +38.4"]["fill"], ACCENT)
        self.assertEqual(by_text["Caracal"]["fill"], TEXT)
        self.assertEqual(by_text["Caracal"]["font"][0], "Segoe UI Semibold")
        self.assertEqual(by_text["BESTE ITEM"]["font"][0], "Segoe UI")
        self.assertEqual(by_text["blijft"]["fill"], COLORS["skip"])
        self.assertEqual(by_text["van plek 1"]["fill"], COLORS["best"])
        self.assertEqual(by_text["uit stash"]["fill"], COLORS["stash"])
        title_sz = abs(by_text["BESTE BORD +38.4"]["font"][1])
        item_sz = abs(by_text["Caracal"]["font"][1])
        note_sz = abs(by_text["blijft"]["font"][1])
        self.assertGreater(title_sz, item_sz)
        self.assertGreater(item_sz, note_sz)

    def test_draw_keeps_labels_inside_window_and_non_overlapping(self) -> None:
        canvas = _FakeCanvas()
        marks = {
            "frames": [
                {"row": "shop", "socket": 0, "slots": 1, "text": "BESTE ITEM · Overslaan", "tone": "skip"},
                {"row": "shop", "socket": 1, "slots": 1, "text": "BESTE ITEM · Nog een label", "tone": "best"},
            ],
            "banner": [
                {"text": "BESTE SKILL: Een hele lange skillnaam", "tone": "best"},
                {"text": "BESTE TEGENSTANDER: Boar · 82% winkans", "tone": "best"},
            ],
        }
        w, h = 1280, 720
        draw(canvas, marks, w, h)
        pills = [c for kind, c, kw in canvas.items if kind == "rect" and kw.get("fill") == SURFACE]
        self.assertEqual(len(pills), 4)
        for x1, y1, x2, y2 in pills:
            self.assertGreaterEqual(x1, 0)
            self.assertGreaterEqual(y1, 0)
            self.assertLessEqual(x2, w)
            self.assertLessEqual(y2, h)
        for i, a in enumerate(pills):
            for b in pills[i + 1:]:
                separated = a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3]
                self.assertTrue(separated, f"Overlappende labels: {a} en {b}")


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

    def create_line(self, *coords, **kw):
        self.items.append(("line", coords, kw))
        return len(self.items) - 1

    def move(self, item: int, dx: float, dy: float) -> None:
        kind, coords, kw = self.items[item]
        if kind == "text":
            x, y = coords
            self.items[item] = (kind, (x + dx, y + dy), kw)
        else:
            shifted = tuple(c + (dx if i % 2 == 0 else dy) for i, c in enumerate(coords))
            self.items[item] = (kind, shifted, kw)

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
