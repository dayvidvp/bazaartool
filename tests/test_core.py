"""Unit and integration tests for Bazaar Helper."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import asyncio
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont, ImageStat

from backend.builds_store import BuildsStore
from backend.config import BAZAAR_DATA_DIR, DATA_DIR, GAME_DATA_DB, LAST_CAPTURE_PNG, PLAYER_PREV_LOG
from backend.gamedata import GameData
from backend.icon_extractor import IconExtractor
from backend.log_watcher import LogWatcher, OwnedItem, RunState
from backend.ocr_scanner import (
    OcrScanner,
    OcrWorker,
    list_monitors,
    match_ocr_lines_to_cards,
    match_ocr_lines_to_encounters,
    match_ocr_lines_to_skills,
)
from backend.optimizer import (
    optimize_placement,
    recommend_encounters,
    recommend_offers,
    recommend_skills,
)
from backend.visual_matcher import VisualCardMatcher


class TestBazaarHelper(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gamedata = GameData(GAME_DATA_DB)

    def test_01_gamedata_loads_and_parses_positional_rules(self) -> None:
        self.assertTrue(self.gamedata.loaded)
        self.assertGreater(len(self.gamedata.playable_items), 1000)
        self.assertGreater(len(self.gamedata.skills_by_id), 500)

        aila = self.gamedata.get_item_by_title("Aila Chibi")
        self.assertIsNotNone(aila)
        self.assertTrue(
            any(r.target_mode == "Neighbor" for r in aila.positional_rules),
            "Aila Chibi should have a Neighbor positional rule",
        )

        eagle = self.gamedata.get_item_by_title("Eagle Talisman")
        self.assertIsNotNone(eagle)
        self.assertTrue(eagle.is_playable)
        self.assertTrue(
            any(r.target_mode == "LeftMostCard" for r in eagle.positional_rules),
            "Eagle Talisman should have a LeftMostCard rule",
        )

    def test_02_log_watcher_replays_prev_log(self) -> None:
        self.assertTrue(PLAYER_PREV_LOG.exists())
        state = RunState(self.gamedata)
        watcher = LogWatcher(PLAYER_PREV_LOG, state)
        events = watcher.load_file_snapshot(PLAYER_PREV_LOG, source="prev")
        self.assertGreater(events, 5)
        self.assertIn(state.hero, {"Mak", "Pygmalien", "Vanessa", "Dooley", "Stelle", "Jules", "Karnok"})
        self.assertGreater(len(state.all_owned_items()), 0)

    def test_03_placement_optimizer_respects_neighbor_and_slots(self) -> None:
        # Build a board with Aila Chibi (buffs Neighbor Weapons), 2 Weapons, and 2 non-Weapons
        aila = self.gamedata.get_item_by_title("Aila Chibi")
        self.assertIsNotNone(aila)
        weapons = [
            c
            for c in self.gamedata.playable_items
            if "Weapon" in c.tags and c.slots == 1 and c.id != aila.id
        ][:2]
        non_weapons = [
            c
            for c in self.gamedata.playable_items
            if "Weapon" not in c.tags and c.slots == 1 and not c.positional_rules
        ][:2]
        self.assertEqual(len(weapons), 2)
        self.assertEqual(len(non_weapons), 2)

        raw_cards = [non_weapons[0], weapons[0], non_weapons[1], weapons[1], aila]
        owned = [
            OwnedItem(
                instance_id=f"itm_{i}",
                template_id=c.id,
                title=c.title,
                size=c.size,
                slots=c.slots,
                tier="Gold",
                socket=i,
                section="Player",
            )
            for i, c in enumerate(raw_cards)
        ]

        res = optimize_placement(owned, self.gamedata)
        self.assertLessEqual(res["used_slots"], 10)
        titles = [x["title"] for x in res["recommended_board"]]
        aila_idx = titles.index(aila.title)
        neighbors = set()
        if aila_idx - 1 >= 0:
            neighbors.add(titles[aila_idx - 1])
        if aila_idx + 1 < len(titles):
            neighbors.add(titles[aila_idx + 1])
        weapon_titles = {w.title for w in weapons}
        self.assertEqual(
            neighbors & weapon_titles,
            weapon_titles,
            f"Expected Aila Chibi between both weapons, got order: {titles}",
        )

    def test_04_offer_recommender_ranks_upgrade_above_off_hero(self) -> None:
        vat = self.gamedata.get_item_by_title("Vat of Acid")
        self.assertIsNotNone(vat)
        off_hero = next(
            c
            for c in self.gamedata.playable_items
            if "Pygmalien" in c.heroes and "Mak" not in c.heroes and c.id != vat.id
        )
        owned = [
            OwnedItem(
                instance_id="itm_vat",
                template_id=vat.id,
                title=vat.title,
                size=vat.size,
                slots=vat.slots,
                tier=vat.starting_tier,
                socket=0,
                section="Player",
            )
        ]
        offers = [
            {"template_id": off_hero.id, "title": off_hero.title, "source": "manual"},
            {"template_id": vat.id, "title": vat.title, "source": "manual"},
        ]
        recs = recommend_offers("Mak", owned, offers, [], self.gamedata)
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[0]["template_id"], vat.id)
        self.assertTrue(recs[0]["is_upgrade"])
        self.assertGreater(recs[0]["score"], recs[1]["score"])

    def test_05_builds_store_fetch_and_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "builds_cache.json"
            store = BuildsStore(self.gamedata, cache_path=cache_file)
            res = asyncio.run(store.refresh(per_hero=5))
            self.assertEqual(res.get("status"), "ok", f"Refresh failed: {res}")
            self.assertGreater(len(store.builds), 5)
            self.assertTrue(cache_file.exists())

            store2 = BuildsStore(self.gamedata, cache_path=cache_file)
            self.assertTrue(store2.load_cache())
            self.assertEqual(len(store2.builds), len(store.builds))

    def test_06_win_ocr_recognizes_real_item_titles(self) -> None:
        worker = OcrWorker()
        worker.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                img_path = Path(tmp) / "synthetic_shop.png"
                img = Image.new("RGB", (640, 260), (16, 20, 30))
                draw = ImageDraw.Draw(img)
                try:
                    font = ImageFont.truetype("arial.ttf", 34)
                except Exception:
                    font = ImageFont.load_default()
                draw.text((30, 30), "Vat of Acid", fill=(255, 225, 130), font=font)
                draw.text((30, 100), "Skyscraper", fill=(255, 255, 255), font=font)
                draw.text((30, 170), "Yo-Yo", fill=(240, 240, 240), font=font)
                img.save(img_path)

                lines = worker.recognize_file(img_path)
                matches = match_ocr_lines_to_cards(lines, self.gamedata)
                matched_titles = {m["title"] for m in matches}
                self.assertIn("Vat of Acid", matched_titles)
                self.assertIn("Skyscraper", matched_titles)
                self.assertIn("Yo-Yo", matched_titles)
        finally:
            worker.stop()

    def test_07_icon_extractor_extracts_real_webp_icons(self) -> None:
        self.assertIsNotNone(BAZAAR_DATA_DIR, "TheBazaar_Data must be detected")
        with tempfile.TemporaryDirectory() as tmp:
            extractor = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, Path(tmp))
            for title in ("Vat of Acid", "Skyscraper", "Yo-Yo", "Pearl"):
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_path = extractor.get_or_extract_icon(card)
                self.assertIsNotNone(icon_path, f"Icon not extracted for {title}")
                self.assertTrue(icon_path.exists())
                with Image.open(icon_path) as im:
                    self.assertEqual(im.format, "WEBP")
                    self.assertEqual(im.mode, "RGB")
                    self.assertGreaterEqual(im.width, 48)
                    self.assertGreaterEqual(im.height, 48)
                    rgb = im.convert("RGB")
                    st = ImageStat.Stat(rgb)
                    # Ensure image has real color variance (not flat/blank)
                    self.assertGreater(max(st.stddev), 12.0, f"{title} icon looks flat")

    def test_08_multimonitor_target_and_cursor_guard(self) -> None:
        monitors = list_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        self.assertTrue(any(m["is_primary"] for m in monitors))

        primary_mon = next(m for m in monitors if m["is_primary"])

        worker = OcrWorker()
        scanner = OcrScanner(self.gamedata, worker, capture_target="primary")
        rect1, _ = scanner.resolve_target_rect()
        self.assertEqual(rect1["left"], primary_mon["left"])
        self.assertEqual(rect1["top"], primary_mon["top"])
        self.assertEqual(rect1["width"], primary_mon["width"])
        self.assertEqual(rect1["height"], primary_mon["height"])

        scanner_auto = OcrScanner(self.gamedata, worker, capture_target="auto")
        rect_auto, _ = scanner_auto.resolve_target_rect()
        self.assertEqual(rect_auto, rect1)

        # Simulate cursor outside target monitor (e.g. on 2nd monitor far outside rect1)
        outside_x = rect1["left"] - 500
        outside_y = rect1["top"] - 500
        with patch("backend.ocr_scanner._get_cursor_pos", return_value=(outside_x, outside_y)):
            res = scanner.scan_near_cursor()
            self.assertEqual(res, [])
            self.assertIn("Hover-Scan wacht", scanner.last_scan_info)

    def test_09_visual_shop_matcher_on_shop_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ext = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, tmp_dir / "icons")
            vm = VisualCardMatcher(self.gamedata, ext, tmp_dir / "fps.json.gz")

            # Build a deterministic 2560x1152 (0.80 * 1440) shop canvas with tan carpet + 3 real cards
            canvas = Image.new("RGB", (2560, 1152), (105, 82, 34))
            placements = [
                ("Succulents", 797, 1),
                ("Money Tree", 941, 3),
                ("Private Hot Springs", 1355, 3),
            ]
            y1, y2 = int(0.320 * 1440), int(0.476 * 1440)
            slot_pitch = 0.055 * 2560
            for title, x1, slots in placements:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p)
                card_w = int(slots * slot_pitch - 0.008 * 2560)
                with Image.open(icon_p) as art:
                    resized = art.convert("RGB").resize((card_w, y2 - y1), Image.Resampling.BILINEAR)
                    canvas.paste(resized, (x1, y1))

            matches = vm.detect_shop_items(canvas, full_height=1440, hero="Pygmalien")
            titles = [m["title"] for m in matches]
            self.assertEqual(titles, ["Succulents", "Money Tree", "Private Hot Springs"])

    def test_10_optimizer_keeps_economy_in_stash_and_pairs_charge_loops(self) -> None:
        pool = [
            ("Brass Knuckles", "Bronze", "Player"),
            ("Marbles", "Bronze", "Player"),
            ("Hot Stones", "Bronze", "Player"),
            ("Yo-Yo", "Silver", "Player"),
            ("Slingshot", "Bronze", "Player"),
            ("Badblocker", "Silver", "Player"),
            ("Cash Register", "Bronze", "Storage"),
            ("Rewards Card", "Bronze", "Storage"),
            ("Skewer", "Bronze", "Storage"),
            ("Atlas Stone", "Silver", "Storage"),
            ("Toolbox", "Bronze", "Storage"),
        ]
        owned = []
        for idx, (title, tier, sec) in enumerate(pool):
            card = self.gamedata.get_item_by_title(title)
            self.assertIsNotNone(card)
            owned.append(
                OwnedItem(
                    instance_id=f"itm_{idx}",
                    template_id=card.id,
                    title=card.title,
                    size=card.size,
                    slots=card.slots,
                    tier=tier,
                    socket=idx,
                    section=sec,
                )
            )

        res = optimize_placement(owned, self.gamedata)
        board_titles = [x["title"] for x in res["recommended_board"]]
        stash_titles = {x["title"] for x in res["recommended_stash"]}

        # 1. Economy items must remain in stash
        self.assertIn("Rewards Card", stash_titles)
        self.assertIn("Cash Register", stash_titles)
        self.assertNotIn("Rewards Card", board_titles)
        self.assertNotIn("Cash Register", board_titles)

        # 2. Marbles & Yo-Yo mutual Charge loop must sit directly adjacent
        self.assertIn("Marbles", board_titles)
        self.assertIn("Yo-Yo", board_titles)
        self.assertEqual(
            abs(board_titles.index("Marbles") - board_titles.index("Yo-Yo")),
            1,
            f"Expected Marbles and Yo-Yo adjacent, got: {board_titles}",
        )

        # 3. Silver Atlas Stone carry kept on combat board
        self.assertIn("Atlas Stone", board_titles)

        # 4. Explanations highlight Charge-loop and don't recommend Rewards Card on board
        exps = " | ".join(res["explanations"])
        self.assertIn("Charge-loop", exps)
        self.assertNotIn("Zet Rewards Card", exps)

    def test_11_visual_board_detector_finds_board_cards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ext = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, tmp_dir / "icons")
            vm = VisualCardMatcher(self.gamedata, ext, tmp_dir / "fps.json.gz")

            canvas = Image.new("RGB", (2560, 1152), (42, 108, 120))
            slot_pitch = 0.0547 * 2560
            board_x0 = 0.2293 * 2560
            y1, y2 = int(0.520 * 1440), int(0.692 * 1440)
            placements = [
                ("Yo-Yo", 1, 1),
                ("Marbles", 2, 1),
                ("Money Furnace", 4, 2),
            ]
            for title, slot_idx, slots in placements:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p)
                x1 = int(board_x0 + slot_idx * slot_pitch)
                card_w = int(slots * slot_pitch - 0.0078 * 2560)
                with Image.open(icon_p) as art:
                    resized = art.convert("RGB").resize((card_w, y2 - y1), Image.Resampling.BILINEAR)
                    canvas.paste(resized, (x1, y1))

            matches = vm.detect_board_items(canvas, full_height=1440, hero="Pygmalien")
            titles = [m["title"] for m in matches]
            self.assertEqual(titles, ["Yo-Yo", "Marbles", "Money Furnace"])

    def test_12_catalog_mapping_and_full_10_slot_board_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ext = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, tmp_dir / "icons")
            knuckles = self.gamedata.get_item_by_title("Brass Knuckles")
            self.assertIsNotNone(knuckles)
            bundle = BAZAAR_DATA_DIR / "StreamingAssets" / "aa" / "StandaloneWindows64" / "card_pygmalien_assets_all.bundle"
            tex_obj = ext._find_texture_obj(knuckles, bundle)
            self.assertIsNotNone(tex_obj)
            self.assertEqual(tex_obj.read().m_Name, "CF_S_PYG_BrassKnuckles_D")

            vm = VisualCardMatcher(self.gamedata, ext, tmp_dir / "fps.json.gz")
            vm.index_all_bundles()

            canvas = Image.new("RGB", (2560, 1152), (42, 108, 120))
            slot_pitch = 0.0547 * 2560
            board_x0 = 0.2293 * 2560
            y1, y2 = int(0.520 * 1440), int(0.692 * 1440)
            placements = [
                ("Hot Stones", 0, 1),
                ("Marbles", 1, 1),
                ("Slingshot", 2, 1),
                ("Yo-Yo", 3, 1),
                ("Toolbox", 4, 2),
                ("Brass Knuckles", 6, 1),
                ("Badblocker", 7, 1),
                ("Money Furnace", 8, 2),
            ]
            for title, slot_idx, slots in placements:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p)
                x1 = int(board_x0 + slot_idx * slot_pitch)
                card_w = int(slots * slot_pitch - 0.0078 * 2560)
                with Image.open(icon_p) as art:
                    resized = art.convert("RGB").resize((card_w, y2 - y1), Image.Resampling.BILINEAR)
                    canvas.paste(resized, (x1, y1))

            matches = vm.detect_board_items(canvas, full_height=1440, hero="Pygmalien")
            titles = [m["title"] for m in matches]
            self.assertEqual(
                titles,
                [
                    "Hot Stones",
                    "Marbles",
                    "Slingshot",
                    "Yo-Yo",
                    "Toolbox",
                    "Brass Knuckles",
                    "Badblocker",
                    "Money Furnace",
                ],
            )
            self.assertEqual(sum(m["slots"] for m in matches), 10)

    def test_13_board_size_scales_with_level_and_caps_optimizer(self) -> None:
        st = RunState(self.gamedata)
        self.assertEqual(st.level, 1)
        self.assertEqual(st.effective_max_slots(), 4)

        # Level-up progression: Lv2 -> 6, Lv3 -> 8, Lv4 -> 10, Lv5 -> 10
        st.process_line("[10:00:01.000] [AppState] State changed from [ChoiceState] to [LevelUpState]")
        self.assertEqual((st.level, st.effective_max_slots()), (2, 6))
        st.process_line("[10:02:01.000] [AppState] State changed from [ChoiceState] to [LevelUpState]")
        self.assertEqual((st.level, st.effective_max_slots()), (3, 8))
        st.process_line("[10:04:01.000] [AppState] State changed from [ChoiceState] to [LevelUpState]")
        self.assertEqual((st.level, st.effective_max_slots()), (4, 10))
        st.process_line("[10:06:01.000] [AppState] State changed from [ChoiceState] to [LevelUpState]")
        self.assertEqual((st.level, st.effective_max_slots()), (5, 10))

        # Socket inference on fresh state: PlayerSocket_1 -> 8, PlayerSocket_0 -> 10
        st2 = RunState(self.gamedata)
        yo = self.gamedata.get_item_by_title("Yo-Yo")
        self.assertIsNotNone(yo)
        st2.process_line(f"[10:00:05.000] [BoardManager] Card Purchased: InstanceId: itm_a1 - TemplateId{yo.id} - Target:PlayerSocket_1 - SectionPlayer")
        self.assertEqual(st2.effective_max_slots(), 8)
        st2.process_line(f"[10:00:08.000] [BoardManager] Card Purchased: InstanceId: itm_a2 - TemplateId{yo.id} - Target:PlayerSocket_0 - SectionPlayer")
        self.assertEqual(st2.effective_max_slots(), 10)

        # Optimizer & recommender respect max_slots=4 on Day 1
        pool_titles = ["Hot Stones", "Marbles", "Slingshot", "Yo-Yo", "Atlas Stone", "Toolbox"]
        owned = []
        for idx, t in enumerate(pool_titles):
            c = self.gamedata.get_item_by_title(t)
            self.assertIsNotNone(c)
            owned.append(OwnedItem(f"itm_{idx}", c.id, c.title, c.size, c.slots, "Bronze", idx, "Player"))

        opt = optimize_placement(owned, self.gamedata, max_slots=4)
        self.assertEqual(opt["max_slots"], 4)
        self.assertLessEqual(opt["used_slots"], 4)
        self.assertGreater(len(opt["recommended_stash"]), 0)

        skewer = self.gamedata.get_item_by_title("Skewer")
        self.assertIsNotNone(skewer)
        recs = recommend_offers(
            "Pygmalien",
            owned,
            [{"template_id": skewer.id, "title": skewer.title, "source": "manual"}],
            [],
            self.gamedata,
            max_slots=4,
        )
        self.assertEqual(len(recs), 1)
        self.assertLessEqual(recs[0]["preview_board"]["used_slots"], 4)

    def test_14_skills_influence_board_placement_and_shop_offers(self) -> None:
        left_eye = self.gamedata.get_skill_by_title("Left Eye")
        right_handed = self.gamedata.get_skill_by_title("Right-Handed")
        final_flame = self.gamedata.get_skill_by_title("Final Flame")
        big_ego = self.gamedata.get_skill_by_title("Big Ego")
        self.assertIsNotNone(left_eye)
        self.assertIsNotNone(right_handed)
        self.assertIsNotNone(final_flame)
        self.assertIsNotNone(big_ego)

        self.assertTrue(any(r.target_mode == "LeftMostCard" for r in left_eye.positional_rules))
        self.assertTrue(any(r.target_mode == "RightMostCard" for r in right_handed.positional_rules))
        self.assertTrue(any(r.target_mode == "RightMostCard" for r in final_flame.positional_rules))
        self.assertGreater(len(big_ego.section_rules), 0)

        # Final Flame buffs rightmost Burn item -> Hot Stones must end up at rightmost slot
        hot_stones = self.gamedata.get_item_by_title("Hot Stones")
        badblocker = self.gamedata.get_item_by_title("Badblocker")
        bandages = self.gamedata.get_item_by_title("Bandages")
        self.assertIsNotNone(hot_stones)
        self.assertIsNotNone(badblocker)
        self.assertIsNotNone(bandages)

        owned_burn = [
            OwnedItem("i1", hot_stones.id, hot_stones.title, hot_stones.size, hot_stones.slots, "Bronze", 0, "Player"),
            OwnedItem("i2", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 1, "Player"),
            OwnedItem("i3", bandages.id, bandages.title, bandages.size, bandages.slots, "Bronze", 2, "Player"),
        ]
        res_flame = optimize_placement(owned_burn, self.gamedata, max_slots=4, skills=[final_flame])
        board_titles = [x["title"] for x in res_flame["recommended_board"]]
        self.assertEqual(board_titles[-1], "Hot Stones")
        self.assertIn("✨ Skill Final Flame", " | ".join(res_flame["explanations"]))

        # Right-Handed buffs rightmost Weapon -> Silver Brass Knuckles beats Bronze Slingshot
        slingshot = self.gamedata.get_item_by_title("Slingshot")
        knuckles = self.gamedata.get_item_by_title("Brass Knuckles")
        self.assertIsNotNone(slingshot)
        self.assertIsNotNone(knuckles)
        owned_wpn = [
            OwnedItem("w1", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 0, "Player"),
            OwnedItem("w2", knuckles.id, knuckles.title, knuckles.size, knuckles.slots, "Silver", 1, "Player"),
            OwnedItem("w3", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 2, "Player"),
        ]
        res_rh = optimize_placement(owned_wpn, self.gamedata, max_slots=6, skills=[right_handed])
        wpn_order = [x["title"] for x in res_rh["recommended_board"] if "Weapon" in x["tags"]]
        self.assertEqual(wpn_order[-1], "Brass Knuckles")
        self.assertIn("✨ Skill Right-Handed", " | ".join(res_rh["explanations"]))

        # Big Ego (Weapon section skill) mentions skill boost on a Weapon shop offer
        skewer = self.gamedata.get_item_by_title("Skewer")
        self.assertIsNotNone(skewer)
        recs = recommend_offers(
            "Pygmalien",
            owned_wpn[:2],
            [{"template_id": skewer.id, "title": skewer.title, "source": "manual"}],
            [],
            self.gamedata,
            max_slots=6,
            skills=[big_ego],
        )
        self.assertEqual(len(recs), 1)
        self.assertIn("Versterkt door skill: Big Ego", " | ".join(recs[0]["reasons"]))

    def test_15_missing_item_art_recovery_and_enchanted_visual_matching(self) -> None:
        self.assertIsNotNone(BAZAAR_DATA_DIR, "TheBazaar_Data must be detected")
        recovered_titles = (
            "Pyg's Gym",
            "Display Case",
            "Business Card",
            "Hypergreens",
            "Ballista",
            "Sharkray",
            "Companion Core",
            "Sapphire",
            "Letter Opener",
            "The Core",
            "Premium Green Piggles",
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ext = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, tmp_dir / "icons")
            for title in recovered_titles:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card, f"Missing card in GameData: {title}")
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p, f"Icon not recovered for {title}")
                self.assertTrue(icon_p.exists())

            vm = VisualCardMatcher(self.gamedata, ext, tmp_dir / "fps.json.gz")

            def _tint(im: Image.Image, r_m: float, g_m: float, b_m: float) -> Image.Image:
                r, g, b = im.split()
                r = r.point(lambda x: min(255, int(x * r_m)))
                g = g.point(lambda x: min(255, int(x * g_m)))
                b = b.point(lambda x: min(255, int(x * b_m)))
                return Image.merge("RGB", (r, g, b))

            # Build shop & board canvases with strong Fiery, Icy, and Obsidian enchant tints
            canvas = Image.new("RGB", (2560, 1152), (105, 82, 34))
            shop_y1, shop_y2 = int(0.314 * 1440), int(0.484 * 1440)
            shop_pitch = 0.055 * 2560
            shop_placements = [
                ("Crook", 865, 2, (1.35, 0.82, 0.55)),       # Fiery orange
                ("Fountain", 1153, 2, (0.60, 0.92, 1.40)),   # Icy blue
            ]
            for title, x1, slots, rgb_mult in shop_placements:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p)
                card_w = int(slots * shop_pitch - 0.008 * 2560)
                with Image.open(icon_p) as art:
                    tinted = _tint(art.convert("RGB"), *rgb_mult).resize(
                        (card_w, shop_y2 - shop_y1), Image.Resampling.BILINEAR
                    )
                    canvas.paste(tinted, (x1, shop_y1))

            board_y1, board_y2 = int(0.520 * 1440), int(0.692 * 1440)
            board_pitch = 0.0547 * 2560
            board_x0 = 0.2293 * 2560
            board_placements = [
                ("Atlas Stone", 2, 2, (0.45, 0.45, 0.52)),   # Obsidian dark
                ("Monocle", 1, 1, (1.30, 1.18, 0.55)),       # Golden yellow
            ]
            for title, slot_idx, slots, rgb_mult in board_placements:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p)
                x1 = int(board_x0 + slot_idx * board_pitch)
                card_w = int(slots * board_pitch - 0.0078 * 2560)
                with Image.open(icon_p) as art:
                    tinted = _tint(art.convert("RGB"), *rgb_mult).resize(
                        (card_w, board_y2 - board_y1), Image.Resampling.BILINEAR
                    )
                    canvas.paste(tinted, (x1, board_y1))

            shop_matches = vm.detect_shop_items(canvas, full_height=1440, hero="Pygmalien")
            self.assertEqual([m["title"] for m in shop_matches], ["Crook", "Fountain"])

            board_matches = vm.detect_board_items(canvas, full_height=1440, hero="Pygmalien")
            self.assertEqual([m["title"] for m in board_matches], ["Monocle", "Atlas Stone"])

            # Plain & striped wooden-shelf backgrounds must yield 0 false positives
            empty = Image.new("RGB", (2560, 1152), (105, 82, 34))
            self.assertEqual(vm.detect_shop_items(empty, full_height=1440, hero="Pygmalien"), [])
            self.assertEqual(vm.detect_board_items(empty, full_height=1440, hero="Pygmalien"), [])

            wood = Image.new("RGB", (2560, 1152), (175, 118, 48))
            wdraw = ImageDraw.Draw(wood)
            for px in range(480, 2080, 24):
                wdraw.rectangle([px, 430, px + 10, 720], fill=(198, 134, 58))
                wdraw.rectangle([px + 12, 430, px + 18, 720], fill=(142, 88, 32))
            self.assertEqual(vm.detect_shop_items(wood, full_height=1440, hero="Pygmalien"), [])

        # LogWatcher must not wipe board/stash on mid-run InitializeRunCommand session recovery
        st = RunState(self.gamedata)
        yoyo = self.gamedata.get_item_by_title("Yo-Yo")
        self.assertIsNotNone(yoyo)
        st.process_line("[12:00:00.000] [StartRunAppState] Loading scenes for run...")
        st.process_line("[12:00:01.000] [AppState] State changed from [StartRunAppState] to [ChoiceState]")
        st.process_line(
            f"[12:01:00.000] [BoardManager] Card Purchased: InstanceId: itm_test1 - TemplateId{yoyo.id} - Target:PlayerSocket_0 - SectionPlayer"
        )
        self.assertEqual(len(st.board), 1)
        # Mid-run reconnect InitializeRunCommand during ChoiceState must preserve board
        st.process_line(
            "[12:51:54.826] [NetworkManager] [HttpGameClient] Command completed: type=InitializeRunCommand, requestId=1, status=200 OK, durationMs=40, result=success, endpoint=/sessions"
        )
        self.assertEqual(len(st.board), 1)
        # Real new run reset still clears board
        st.process_line("[13:00:00.000] [AppState] State changed from [null] to [StartRunAppState]")
        self.assertEqual(len(st.board), 0)

        # 3-letter item titles inside multi-word OCR lines must be recognized
        ocr_res = match_ocr_lines_to_cards(
            [{"text": "Bronze SMG 4", "x": 100, "y": 200}],
            self.gamedata,
            hero="Dooley",
        )
        self.assertTrue(any(m["title"] == "SMG" for m in ocr_res), f"Expected SMG in {ocr_res}")

    def test_16_choice_detection_skills_and_encounters(self) -> None:
        self.assertIsNotNone(BAZAAR_DATA_DIR, "TheBazaar_Data must be detected")

        # 1. GameData parses skill art_keys and encounter descriptions
        skills_with_art = [s for s in self.gamedata.playable_skills if s.art_key]
        self.assertGreaterEqual(len(skills_with_art), 550)

        pol = self.gamedata.get_encounter_by_title("Pol")
        aila = self.gamedata.get_encounter_by_title("Aila")
        bjorn = self.gamedata.get_encounter_by_title("Bjorn")
        eli = self.gamedata.get_encounter_by_title("Eli")
        self.assertIsNotNone(pol)
        self.assertIsNotNone(aila)
        self.assertIsNotNone(bjorn)
        self.assertIsNotNone(eli)
        self.assertTrue(pol.is_shop)
        self.assertIn("Large", pol.focus_sizes)
        self.assertTrue(aila.is_shop)
        self.assertIn("Weapon", aila.focus_tags)
        self.assertTrue(bjorn.is_skill_vendor)

        # 2. Skill icons extract & visual skill token detection works with zero empty false positives
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ext = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, tmp_dir / "icons")
            for sk_title in ("Left Eye", "Right-Handed", "Final Flame", "Big Ego"):
                sk = self.gamedata.get_skill_by_title(sk_title)
                self.assertIsNotNone(sk)
                p = ext.get_or_extract_skill_icon(sk)
                self.assertIsNotNone(p, f"Missing skill icon for {sk_title}")
                self.assertTrue(p.exists())

            vm = VisualCardMatcher(
                self.gamedata,
                ext,
                tmp_dir / "fps.json.gz",
                skill_cache_path=tmp_dir / "skill_fps.json.gz",
            )
            vm.ensure_skills_indexed()
            self.assertGreaterEqual(len(vm._skill_fps_by_id), 500)

            canvas = Image.new("RGB", (2560, 1152), (55, 68, 92))
            diam = int(0.10 * 1440)  # 144px
            yc = int(0.41 * 1440)
            y1 = yc - diam // 2
            placements = [("Left Eye", 840), ("Big Ego", 1220), ("Final Flame", 1580)]
            for title, x1 in placements:
                sk = self.gamedata.get_skill_by_title(title)
                self.assertIsNotNone(sk)
                p = ext.get_or_extract_skill_icon(sk)
                self.assertIsNotNone(p)
                with Image.open(p) as art:
                    resized = art.convert("RGB").resize((diam, diam), Image.Resampling.BILINEAR)
                    canvas.paste(resized, (x1, y1))

            found_skills = vm.detect_skill_choices(canvas, full_height=1440, hero="Pygmalien")
            self.assertEqual([s["title"] for s in found_skills], ["Left Eye", "Big Ego", "Final Flame"])

            empty = Image.new("RGB", (2560, 1152), (105, 82, 34))
            self.assertEqual(vm.detect_skill_choices(empty, full_height=1440, hero="Pygmalien"), [])

        # 3. LogWatcher choice_context state machine
        st = RunState(self.gamedata)
        st.process_line("[13:00:00.000] [AppState] State changed from [null] to [StartRunAppState]")
        st.process_line("[13:00:01.000] [AppState] State changed from [StartRunAppState] to [ChoiceState]")
        self.assertEqual(st.choice_context["kind"], "shop_choice")
        seq1 = st.choice_context["seq"]

        st.process_line("[13:00:05.000] [AppState] State changed from [ChoiceState] to [EncounterState]")
        st.process_line(
            f"[13:00:05.010] [BoardManager] Card Purchased: InstanceId: enc_test1 - TemplateId{aila.id} - Target:OpponentSocket_5 - SectionOpponent"
        )
        self.assertEqual(st.choice_context["kind"], "item_shop")
        self.assertEqual(st.choice_context["encounter_title"], "Aila")
        seq2 = st.choice_context["seq"]
        self.assertGreater(seq2, seq1)

        st.process_line("[13:00:10.000] [NetworkManager] [HttpGameClient] Command completed: type=RerollCommand, requestId=3, status=200 OK, result=success, endpoint=/commands")
        self.assertGreater(st.choice_context["seq"], seq2)

        st.process_line("[13:00:15.000] [AppState] State changed from [EncounterState] to [LevelUpState]")
        self.assertEqual(st.choice_context["kind"], "level_up")

        st.process_line("[13:00:20.000] [AppState] State changed from [LevelUpState] to [LootState]")
        self.assertEqual(st.choice_context["kind"], "loot")

        st.process_line("[13:00:25.000] [AppState] State changed from [LootState] to [ChoiceState]")
        st.process_line(
            f"[13:00:26.000] [BoardManager] Card Purchased: InstanceId: enc_bj1 - TemplateId{bjorn.id} - Target:OpponentSocket_5 - SectionOpponent"
        )
        self.assertEqual(st.choice_context["kind"], "skill_shop")

        st.process_line("[13:00:35.000] [AppState] State changed from [EncounterState] to [PVPCombatState]")
        self.assertEqual(st.choice_context["kind"], "none")
        self.assertEqual(st.offered_items, [])
        self.assertEqual(st.offered_skills, [])
        self.assertEqual(st.offered_encounters, [])

        # 4. OCR matching for skills and encounters (including description matching)
        sk_ocr = match_ocr_lines_to_skills(
            [{"text": "Right-Handed", "x": 400, "y": 300}, {"text": "Final Flame", "x": 900, "y": 300}],
            self.gamedata,
            hero="Pygmalien",
        )
        self.assertEqual({s["title"] for s in sk_ocr}, {"Right-Handed", "Final Flame"})

        enc_ocr = match_ocr_lines_to_encounters(
            [{"text": "Sells Large items", "x": 500, "y": 320}, {"text": "Aila", "x": 900, "y": 320}],
            self.gamedata,
        )
        self.assertIn("Pol", {e["title"] for e in enc_ocr})
        self.assertIn("Aila", {e["title"] for e in enc_ocr})

        # 5. Skill & encounter recommendations rank matching choices higher
        knuckles = self.gamedata.get_item_by_title("Brass Knuckles")
        slingshot = self.gamedata.get_item_by_title("Slingshot")
        right_handed = self.gamedata.get_skill_by_title("Right-Handed")
        final_flame = self.gamedata.get_skill_by_title("Final Flame")
        self.assertIsNotNone(knuckles)
        self.assertIsNotNone(slingshot)
        self.assertIsNotNone(right_handed)
        self.assertIsNotNone(final_flame)

        wpn_board = [
            OwnedItem("i1", knuckles.id, knuckles.title, knuckles.size, knuckles.slots, "Silver", 0, "Player"),
            OwnedItem("i2", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 1, "Player"),
        ]
        sk_recs = recommend_skills(
            "Pygmalien",
            wpn_board,
            [{"template_id": final_flame.id}, {"template_id": right_handed.id}],
            [],
            self.gamedata,
            max_slots=6,
        )
        self.assertEqual(sk_recs[0]["title"], "Right-Handed")

        enc_recs = recommend_encounters(
            "Pygmalien",
            wpn_board,
            [{"template_id": eli.id}, {"template_id": aila.id}],
            [],
            self.gamedata,
            max_slots=6,
            day=2,
        )
        self.assertEqual(enc_recs[0]["title"], "Aila")

    def test_17_enchantments_affect_board_placement_and_synergy(self) -> None:
        billboard = self.gamedata.get_item_by_title("Billboard")
        atlas = self.gamedata.get_item_by_title("Atlas Stone")
        yoyo = self.gamedata.get_item_by_title("Yo-Yo")
        slingshot = self.gamedata.get_item_by_title("Slingshot")
        statue = self.gamedata.get_item_by_title("Dragon Statue")
        badblocker = self.gamedata.get_item_by_title("Badblocker")
        self.assertIsNotNone(billboard)
        self.assertIsNotNone(atlas)
        self.assertIsNotNone(yoyo)
        self.assertIsNotNone(slingshot)
        self.assertIsNotNone(statue)
        self.assertIsNotNone(badblocker)

        # 1. Effective item resolution merges tags, produces, multicast, and positional rules
        obs_billboard = self.gamedata.get_effective_item(billboard.id, "Obsidian")
        self.assertIsNotNone(obs_billboard)
        self.assertIn("Weapon", obs_billboard.tags)
        self.assertIn("Damage", obs_billboard.produces)
        self.assertNotIn("Weapon", billboard.tags)  # Base card stays unmutated

        fiery_atlas = self.gamedata.get_effective_item(atlas.id, "Fiery")
        self.assertIsNotNone(fiery_atlas)
        self.assertIn("Burn", fiery_atlas.hidden_tags)
        self.assertIn("Burn", fiery_atlas.produces)
        self.assertNotIn("Burn", atlas.produces)

        shiny_yoyo = self.gamedata.get_effective_item(yoyo.id, "Shiny")
        self.assertIsNotNone(shiny_yoyo)
        self.assertTrue(shiny_yoyo.has_scaling)
        self.assertGreater(
            int((shiny_yoyo.tier_attributes.get("Silver") or {}).get("Multicast") or 1),
            1,
        )

        turbo_statue = self.gamedata.get_effective_item(statue.id, "Turbo")
        self.assertIsNotNone(turbo_statue)
        self.assertTrue(
            any(r.target_mode == "Neighbor" and r.action_type == "TActionCardHaste" for r in turbo_statue.positional_rules)
        )

        # 2. Final Flame (rightmost Burn item) -> Fiery Atlas Stone becomes Burn & moves rightmost
        final_flame = self.gamedata.get_skill_by_title("Final Flame")
        right_handed = self.gamedata.get_skill_by_title("Right-Handed")
        self.assertIsNotNone(final_flame)
        self.assertIsNotNone(right_handed)

        owned_burn = [
            OwnedItem("e1", atlas.id, atlas.title, atlas.size, atlas.slots, "Bronze", 0, "Player", enchantment="Fiery"),
            OwnedItem("e2", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 1, "Player"),
        ]
        res_ff = optimize_placement(owned_burn, self.gamedata, max_slots=4, skills=[final_flame])
        self.assertEqual([x["title"] for x in res_ff["recommended_board"]][-1], "Atlas Stone")
        self.assertIn("Fiery", " | ".join(res_ff["explanations"]))

        # 3. Right-Handed (rightmost Weapon) -> Obsidian Billboard becomes a Weapon
        owned_obs = [
            OwnedItem("e3", billboard.id, billboard.title, billboard.size, billboard.slots, "Gold", 0, "Player", enchantment="Obsidian"),
            OwnedItem("e4", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 2, "Player"),
            OwnedItem("e5", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 3, "Player"),
        ]
        res_obs = optimize_placement(owned_obs, self.gamedata, max_slots=6, skills=[right_handed])
        wpn_titles = [x["title"] for x in res_obs["recommended_board"] if "Weapon" in x["tags"]]
        self.assertEqual(wpn_titles[-1], "Billboard")

        # 4. Turbo Dragon Statue gains Neighbor Haste trigger -> placed directly adjacent to active items
        owned_statue = [
            OwnedItem("s1", statue.id, statue.title, statue.size, statue.slots, "Silver", 0, "Player", enchantment="Turbo"),
            OwnedItem("s2", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 1, "Player"),
            OwnedItem("s3", yoyo.id, yoyo.title, yoyo.size, yoyo.slots, "Silver", 2, "Player"),
            OwnedItem("s4", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 3, "Player"),
        ]
        res_statue = optimize_placement(owned_statue, self.gamedata, max_slots=6)
        st_board = [x["title"] for x in res_statue["recommended_board"]]
        idx_st = st_board.index("Dragon Statue")
        neighbors = {
            st_board[j]
            for j in (idx_st - 1, idx_st + 1)
            if 0 <= j < len(st_board)
        }
        self.assertTrue(bool(neighbors & {"Slingshot", "Yo-Yo"}), f"Expected Dragon Statue adjacent to active item, got {st_board}")

        # 5. Shiny Slingshot beats unenchanted Slingshot for Right-Handed rightmost Weapon slot
        owned_two_sling = [
            OwnedItem("a1", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 0, "Player", enchantment="Shiny"),
            OwnedItem("a2", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 1, "Player", enchantment=""),
            OwnedItem("a3", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 2, "Player"),
        ]
        res_shiny = optimize_placement(owned_two_sling, self.gamedata, max_slots=6, skills=[right_handed])
        wpn_rows = [x for x in res_shiny["recommended_board"] if "Weapon" in x["tags"]]
        self.assertEqual(wpn_rows[-1]["enchantment"], "Shiny")

        # 6. OCR prefix detection ("Fiery Atlas Stone")
        ocr_ench = match_ocr_lines_to_cards(
            [{"text": "Fiery Atlas Stone", "x": 400, "y": 300}],
            self.gamedata,
            hero="Pygmalien",
        )
        self.assertEqual(ocr_ench[0]["title"], "Atlas Stone")
        self.assertEqual(ocr_ench[0].get("enchantment"), "Fiery")

        # 7. FastAPI PATCH /api/owned/{id} with enchantment returns 200 and updates optimization
        from fastapi.testclient import TestClient
        from backend.main import app

        with TestClient(app) as client:
            self.assertEqual(client.post("/api/reset-run").status_code, 200)
            r_add = client.post("/api/owned", json={"template_id": atlas.id, "section": "Player"})
            self.assertEqual(r_add.status_code, 200)
            added_id = r_add.json()["state"]["board"][-1]["instance_id"]
            r_patch = client.patch(f"/api/owned/{added_id}", json={"enchantment": "Fiery"})
            self.assertEqual(r_patch.status_code, 200)
            patched_cards = r_patch.json()["optimization"]["recommended_board"]
            patched = next((it for it in patched_cards if it["instance_id"] == added_id), None)
            self.assertIsNotNone(patched)
            self.assertEqual(patched["enchantment"], "Fiery")
            self.assertIn("Burn", patched["produces"] if "produces" in patched else patched["hidden_tags"])

    def test_18_manual_enchantment_ui_and_available_enchantments(self) -> None:
        from fastapi.testclient import TestClient
        from backend.main import app

        card = self.gamedata.get_item_by_title("Katana") or next(
            (c for c in self.gamedata.playable_items if c.enchantments),
            None,
        )
        self.assertIsNotNone(card)
        self.assertTrue(bool(card.enchantments))

        with TestClient(app) as client:
            r_idx = client.get("/")
            self.assertEqual(r_idx.status_code, 200)
            self.assertIn("no-store", r_idx.headers.get("cache-control", "").lower())
            html = r_idx.text
            self.assertRegex(html, r"styles\.css\?v=\d+")
            self.assertRegex(html, r"app\.js\?v=\d+")
            self.assertIn('id="board-slot-effects"', html)
            self.assertNotIn('id="btn-enchantments"', html)
            self.assertNotIn('id="enchant-dialog"', html)

            r_reset = client.post("/api/reset-run")
            self.assertEqual(r_reset.status_code, 200)

            r_add = client.post("/api/owned", json={"template_id": card.id, "section": "Player"})
            self.assertEqual(r_add.status_code, 200)
            board_items = r_add.json()["state"]["board"]
            self.assertEqual(len(board_items), 1)
            iid = board_items[0]["instance_id"]
            self.assertIsInstance(board_items[0].get("available_enchantments"), dict)
            self.assertGreater(len(board_items[0]["available_enchantments"]), 0)

            r_ench = client.patch(f"/api/owned/{iid}", json={"enchantment": "Fiery"})
            self.assertEqual(r_ench.status_code, 200)
            d_ench = r_ench.json()
            self.assertEqual(d_ench["state"]["board"][0]["enchantment"], "Fiery")
            self.assertEqual(d_ench["optimization"]["recommended_board"][0]["enchantment"], "Fiery")

            r_clear = client.patch(f"/api/owned/{iid}", json={"enchantment": ""})
            self.assertEqual(r_clear.status_code, 200)
            d_clear = r_clear.json()
            self.assertEqual(d_clear["state"]["board"][0]["enchantment"], "")
            self.assertEqual(d_clear["optimization"]["recommended_board"][0]["enchantment"], "")

    def test_19_best_placement_button_and_board_plus_stash_optimization(self) -> None:
        from fastapi.testclient import TestClient
        from backend.main import app

        rewards = self.gamedata.get_item_by_title("Rewards Card")
        slingshot = self.gamedata.get_item_by_title("Slingshot")
        yoyo = self.gamedata.get_item_by_title("Yo-Yo")
        marbles = self.gamedata.get_item_by_title("Marbles")
        atlas = self.gamedata.get_item_by_title("Atlas Stone")
        self.assertIsNotNone(rewards)
        self.assertIsNotNone(slingshot)
        self.assertIsNotNone(yoyo)
        self.assertIsNotNone(marbles)
        self.assertIsNotNone(atlas)

        with TestClient(app) as client:
            r_idx = client.get("/")
            self.assertEqual(r_idx.status_code, 200)
            html = r_idx.text
            self.assertIn('id="btn-best-placement"', html)
            self.assertIn('id="opt-banner"', html)
            self.assertIn('id="btn-apply-opt"', html)

            self.assertEqual(client.post("/api/reset-run").status_code, 200)
            self.assertEqual(
                client.post("/api/board-size", json={"max_slots": 4}).status_code,
                200,
            )

            # Put weak / economy items on Board and strong synergistic items in Stash
            self.assertEqual(
                client.post("/api/owned", json={"template_id": rewards.id, "section": "Player", "tier": "Bronze"}).status_code,
                200,
            )
            self.assertEqual(
                client.post("/api/owned", json={"template_id": slingshot.id, "section": "Player", "tier": "Bronze"}).status_code,
                200,
            )
            r_yo = client.post("/api/owned", json={"template_id": yoyo.id, "section": "Storage", "tier": "Silver"})
            self.assertEqual(r_yo.status_code, 200)
            yo_id = r_yo.json()["state"]["stash"][-1]["instance_id"]

            r_mb = client.post("/api/owned", json={"template_id": marbles.id, "section": "Storage", "tier": "Silver"})
            self.assertEqual(r_mb.status_code, 200)
            mb_id = r_mb.json()["state"]["stash"][-1]["instance_id"]

            r_at = client.post("/api/owned", json={"template_id": atlas.id, "section": "Storage", "tier": "Silver"})
            self.assertEqual(r_at.status_code, 200)
            at_id = r_at.json()["state"]["stash"][-1]["instance_id"]

            r_opt = client.post("/api/optimize-board")
            self.assertEqual(r_opt.status_code, 200)
            opt = r_opt.json()["optimization"]
            self.assertLessEqual(opt["used_slots"], 4)
            self.assertTrue(opt["has_changes"])
            self.assertGreater(opt["score_delta"], 0.0)
            self.assertTrue(len(opt["from_stash_ids"]) > 0)
            self.assertEqual(opt["board_pool_count"], 2)
            self.assertEqual(opt["stash_pool_count"], 3)

            rec_ids = {it["instance_id"] for it in opt["recommended_board"]}
            self.assertTrue(bool(rec_ids & {yo_id, mb_id, at_id}))

            # Apply optimization and verify state now reflects the optimal layout
            r_apply = client.post("/api/apply-optimization")
            self.assertEqual(r_apply.status_code, 200)
            applied = r_apply.json()
            board_ids = {it["instance_id"] for it in applied["state"]["board"]}
            self.assertEqual(board_ids, rec_ids)
            self.assertFalse(applied["optimization"]["has_changes"])
            self.assertEqual(applied["optimization"]["score_delta"], 0.0)
            self.assertEqual(applied["optimization"]["from_stash_ids"], [])

    def test_20_board_slot_effects_drive_optimal_placement(self) -> None:
        from fastapi.testclient import TestClient
        from backend.main import app

        pancakes = self.gamedata.get_item_by_title("Pancakes")
        decanter = self.gamedata.get_item_by_title("Decanter")
        slingshot = self.gamedata.get_item_by_title("Slingshot")
        badblocker = self.gamedata.get_item_by_title("Badblocker")
        self.assertIsNotNone(pancakes)
        self.assertIsNotNone(decanter)
        self.assertIsNotNone(slingshot)
        self.assertIsNotNone(badblocker)
        self.assertTrue(pancakes.wants_heated)
        self.assertTrue(decanter.wants_chilled)

        # 1. Full 4-slot board with Chilled on slot 0 and Heated on slot 3
        items = [
            OwnedItem("p1", pancakes.id, pancakes.title, pancakes.size, pancakes.slots, "Bronze", 0, "Player"),
            OwnedItem("d1", decanter.id, decanter.title, decanter.size, decanter.slots, "Bronze", 1, "Player"),
            OwnedItem("s1", slingshot.id, slingshot.title, slingshot.size, slingshot.slots, "Bronze", 2, "Player"),
            OwnedItem("b1", badblocker.id, badblocker.title, badblocker.size, badblocker.slots, "Bronze", 3, "Player"),
        ]
        res = optimize_placement(
            items, self.gamedata, max_slots=4, slot_effects={0: "Chilled", 3: "Heated"}
        )
        by_title = {it["title"]: it["slot_start"] for it in res["recommended_board"]}
        self.assertEqual(by_title["Decanter"], 0)
        self.assertEqual(by_title["Pancakes"], 3)
        exps = " | ".join(res["explanations"])
        self.assertIn("Heated", exps)
        self.assertIn("Chilled", exps)

        # 2. Music Note (Note_A = Weapon) attracts Slingshot onto that exact slot
        res_note = optimize_placement(
            items, self.gamedata, max_slots=4, slot_effects={1: "Note_A"}
        )
        note_by_title = {it["title"]: it["slot_start"] for it in res_note["recommended_board"]}
        self.assertEqual(note_by_title["Slingshot"], 1)

        # 3. Sparse 6-slot board: optimizer places items into non-contiguous effect slots
        sparse_res = optimize_placement(
            items[:2], self.gamedata, max_slots=6, slot_effects={0: "Heated", 5: "Chilled"}
        )
        sparse_map = {it["title"]: it["slot_start"] for it in sparse_res["recommended_board"]}
        self.assertEqual(sparse_map["Pancakes"], 0)
        self.assertEqual(sparse_map["Decanter"], 5)

        # 4. Endpoint /api/slot-effects persists, drives recommendation, and clears cleanly
        with TestClient(app) as client:
            self.assertEqual(client.post("/api/reset-run").status_code, 200)
            self.assertEqual(client.post("/api/board-size", json={"max_slots": 4}).status_code, 200)
            for card in (pancakes, decanter, slingshot, badblocker):
                self.assertEqual(
                    client.post("/api/owned", json={"template_id": card.id, "section": "Player"}).status_code,
                    200,
                )
            r_se1 = client.post("/api/slot-effects", json={"slot": 0, "effect": "Chilled"})
            self.assertEqual(r_se1.status_code, 200)
            r_se2 = client.post("/api/slot-effects", json={"slot": 3, "effect": "Heated"})
            self.assertEqual(r_se2.status_code, 200)
            d = r_se2.json()
            self.assertEqual(d["state"]["slot_effects"], {"0": "Chilled", "3": "Heated"})
            rec_map = {it["title"]: it["slot_start"] for it in d["optimization"]["recommended_board"]}
            self.assertEqual(rec_map["Decanter"], 0)
            self.assertEqual(rec_map["Pancakes"], 3)

            r_clr = client.post("/api/slot-effects", json={"slot": 0, "effect": ""})
            self.assertEqual(r_clr.status_code, 200)
            self.assertEqual(r_clr.json()["state"]["slot_effects"], {"3": "Heated"})

    def test_21_no_piggles_false_positive_and_stash_open_detection(self) -> None:
        from fastapi.testclient import TestClient
        from PIL import ImageDraw
        from backend.config import LAST_CAPTURE_PNG
        from backend.main import app
        from backend.visual_matcher import is_stash_open

        # 1. If a real stash screenshot is present, verify stash-open & no Piggles/Candles FP
        if LAST_CAPTURE_PNG.exists():
            with Image.open(LAST_CAPTURE_PNG) as real_img:
                real_rgb = real_img.convert("RGB")
                real_full_h = int(round(real_rgb.height / 0.80))
                if is_stash_open(real_rgb, full_height=real_full_h):
                    ext_real = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, Path(tempfile.mkdtemp()) / "icons")
                    vm_real = VisualCardMatcher(self.gamedata, ext_real, DATA_DIR / "art_fingerprints_v3.json.gz")
                    shop_m = vm_real.detect_shop_items(real_rgb, full_height=real_full_h, hero="Jules")
                    shop_titles = {m["title"] for m in shop_m}
                    self.assertNotIn("Premium Yellow Piggles", shop_titles)
                    self.assertNotIn("Candles", shop_titles)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ext = IconExtractor(self.gamedata, BAZAAR_DATA_DIR, tmp_dir / "icons")
            vm = VisualCardMatcher(self.gamedata, ext, tmp_dir / "fps.json.gz")
            vm.ensure_hero_indexed("Jules")
            vm.ensure_hero_indexed("Pygmalien")

            # 2. Warm-wood empty tray canvas with ribbed end-caps must produce 0 shop detections
            wood_only = Image.new("RGB", (2560, 1152), (138, 92, 42))
            draw_w = ImageDraw.Draw(wood_only)
            for stripe_y in range(int(0.314 * 1440), int(0.484 * 1440), 18):
                draw_w.rectangle([int(0.22 * 2560), stripe_y, int(0.78 * 2560), stripe_y + 8], fill=(166, 114, 54))
            self.assertEqual(vm.detect_shop_items(wood_only, full_height=1440, hero="Jules"), [])
            self.assertFalse(is_stash_open(wood_only, full_height=1440))

            # 3. Solid cyan screen is rejected as non-stash (cart_interior / left_tent guard)
            solid_cyan = Image.new("RGB", (2560, 1152), (40, 200, 255))
            self.assertFalse(is_stash_open(solid_cyan, full_height=1440))

            # 4. Build synthetic open-stash canvas with cyan frame + arrow + 3 Jules items
            stash_canvas = wood_only.copy()
            draw = ImageDraw.Draw(stash_canvas)
            # Dark wooden interior inside top-right stash button (0.64..0.76, 0.12..0.245)
            draw.rectangle(
                [int(0.635 * 2560), int(0.115 * 1440), int(0.765 * 2560), int(0.250 * 1440)],
                fill=(95, 62, 34),
            )
            # Cyan open-stash border edges & arrow on top-right chest box
            draw.rectangle([int(0.564 * 2560), int(0.090 * 1440), int(0.584 * 2560), int(0.295 * 1440)], fill=(65, 205, 255))
            draw.rectangle([int(0.564 * 2560), int(0.270 * 1440), int(0.785 * 2560), int(0.295 * 1440)], fill=(65, 205, 255))
            draw.rectangle([int(0.568 * 2560), int(0.190 * 1440), int(0.625 * 2560), int(0.285 * 1440)], fill=(70, 210, 255))

            y1, y2 = int(0.314 * 1440), int(0.484 * 1440)
            slot_pitch = 0.055 * 2560
            for title, x1, sl in [("Pantry", 799, 3), ("Strawberries", 1224, 1), ("Veggie Garden", 1362, 3)]:
                card = self.gamedata.get_item_by_title(title)
                self.assertIsNotNone(card)
                icon_p = ext.get_or_extract_icon(card)
                self.assertIsNotNone(icon_p)
                cw = int(sl * slot_pitch - 0.008 * 2560)
                with Image.open(icon_p) as art:
                    stash_canvas.paste(art.convert("RGB").resize((cw, y2 - y1), Image.Resampling.BILINEAR), (x1, y1))

            self.assertTrue(is_stash_open(stash_canvas, full_height=1440))
            detected = vm.detect_stash_items(stash_canvas, full_height=1440, hero="Jules")
            det_titles = [m["title"] for m in detected]
            self.assertEqual(det_titles, ["Pantry", "Strawberries", "Veggie Garden"])
            self.assertNotIn("Premium Yellow Piggles", det_titles)
            self.assertNotIn("Candles", det_titles)

            # 5. OcrScanner.scan_choices returns mode='stash' and empty shop offers on stash screen
            scanner = OcrScanner(self.gamedata, OcrWorker(), visual_matcher=vm)
            with patch.object(scanner, "capture_game_region", return_value=(stash_canvas, "TestMon", 1440)), \
                 patch("backend.ocr_scanner.LAST_CAPTURE_PNG", tmp_dir / "cap.png"):
                sc = scanner.scan_choices(hero="Jules")
            self.assertEqual(sc["mode"], "stash")
            self.assertEqual(sc["items"], [])
            self.assertEqual([m["title"] for m in sc["stash_items"]], ["Pantry", "Strawberries", "Veggie Garden"])

        # 6. /api/stash-view toggles stash_open cleanly
        with TestClient(app) as client:
            r_on = client.post("/api/stash-view", json={"open": True})
            self.assertEqual(r_on.status_code, 200)
            self.assertTrue(r_on.json()["state"]["stash_open"])
            r_off = client.post("/api/stash-view", json={"open": False})
            self.assertEqual(r_off.status_code, 200)
            self.assertFalse(r_off.json()["state"]["stash_open"])

    def test_22_gamedata_loads_monster_encounters(self) -> None:
        import sqlite3

        self.assertGreater(len(self.gamedata.monsters_by_encounter_id), 100)

        chilly = self.gamedata.get_monster_by_title("Chilly Charles")
        self.assertIsNotNone(chilly)
        self.assertIs(self.gamedata.get_monster(chilly.encounter_id), chilly)
        self.assertIn(chilly.encounter_id, self.gamedata.monsters_by_encounter_id)
        self.assertGreater(chilly.health_max, 0)
        self.assertGreater(chilly.level, 0)
        self.assertGreaterEqual(len(chilly.items), 1)
        self.assertEqual([it.socket for it in chilly.items], sorted(it.socket for it in chilly.items))
        self.assertTrue(any(it.enchantment == "Icy" for it in chilly.items))
        self.assertGreaterEqual(len(chilly.skills), 1)
        self.assertIn("Chilled", chilly.slot_effects.values())

        enc = self.gamedata.get_encounter(chilly.encounter_id)
        self.assertIsNotNone(enc)
        self.assertEqual(enc.card_type, "TCardEncounterCombat")

        ban = self.gamedata.get_monster_by_title("Banannibal")
        self.assertIsNotNone(ban)
        self.assertGreater(ban.health_max, 0)
        self.assertGreaterEqual(len(ban.items), 1)
        self.assertTrue(all(it.template_id and it.tier for it in ban.items))

        # Graceful fallback on a DB without a monsters table
        with tempfile.TemporaryDirectory() as tmp:
            min_db = Path(tmp) / "minimal.db"
            conn = sqlite3.connect(min_db)
            conn.execute("CREATE TABLE cards (Id TEXT PRIMARY KEY, Data BLOB NOT NULL)")
            conn.commit()
            conn.close()
            gd_min = GameData(min_db)
            self.assertTrue(gd_min.loaded)
            self.assertEqual(gd_min.monsters_by_encounter_id, {})


    def test_24_expedition_tickets_are_not_combat_items(self) -> None:
        """HOME-252: tickets doen niets in een gevecht; Ticket Terra blijft een gevechtsitem."""
        from backend.optimizer import compute_item_combat_power

        for name in ("Temple Expedition Ticket", "Crash Site Ticket", "Tiny World Ticket"):
            card = self.gamedata.get_item_by_title(name)
            self.assertIsNotNone(card, name)
            self.assertFalse(card.is_combat_item, name)
        terra = self.gamedata.get_item_by_title("Ticket Terra")
        self.assertTrue(terra.is_combat_item)

        ticket = self.gamedata.get_item_by_title("Temple Expedition Ticket")
        weapon = next(
            c for c in self.gamedata.playable_items
            if c.is_combat_item and c.cooldown_ms > 0 and "Weapon" in c.tags
        )
        meta = {ticket.id: 20}
        t_pow = compute_item_combat_power(OwnedItem('t1', ticket.id, ticket.title, ticket.size, ticket.slots, ticket.starting_tier, 0, 'Player'), ticket, meta)
        w_pow = compute_item_combat_power(OwnedItem('w1', weapon.id, weapon.title, weapon.size, weapon.slots, weapon.starting_tier, 0, 'Player'), weapon, None)
        self.assertLess(t_pow, w_pow)

    def test_23_recommend_encounters_win_rate_for_monster_fight(self) -> None:
        from backend import optimizer
        from backend.combat_sim import from_monster
        from backend.optimizer import recommend_encounters

        chilly = self.gamedata.get_monster_by_title("Chilly Charles")
        ban = self.gamedata.get_monster_by_title("Banannibal")
        self.assertIsNotNone(chilly)
        self.assertIsNotNone(ban)
        other = next(e for e in self.gamedata.playable_encounters if e.card_type != "TCardEncounterCombat")
        player = from_monster(ban, self.gamedata)  # bord van Banannibal als speler
        offers = [{"template_id": chilly.encounter_id}, {"template_id": other.id}]

        optimizer._WIN_CACHE.clear()
        recs = recommend_encounters("Vanessa", [], offers, [], self.gamedata, day=3, player=player)
        by_id = {r["template_id"]: r for r in recs}
        fight = by_id[chilly.encounter_id]
        self.assertIsNotNone(fight["win_rate"])
        self.assertGreaterEqual(fight["win_rate"], 0.0)
        self.assertLessEqual(fight["win_rate"], 1.0)
        self.assertLessEqual(fight["win_ci_low"], fight["win_rate"])
        self.assertGreaterEqual(fight["win_ci_high"], fight["win_rate"])
        self.assertEqual(fight["win_sim"]["monster"], "Chilly Charles")
        self.assertGreater(fight["win_sim"]["runs"], 0)
        self.assertIsNone(by_id[other.id]["win_rate"])

        # Gecachet per bord/HP: tweede aanroep simuleert niet opnieuw
        recs2 = recommend_encounters("Vanessa", [], offers, [], self.gamedata, day=3, player=player)
        fight2 = next(r for r in recs2 if r["template_id"] == chilly.encounter_id)
        self.assertIs(fight2["win_sim"], fight["win_sim"])

        # Kans weegt mee in de score; zonder speler geen sim
        base = recommend_encounters("Vanessa", [], offers, [], self.gamedata, day=3)
        fight0 = next(r for r in base if r["template_id"] == chilly.encounter_id)
        self.assertIsNone(fight0["win_rate"])
        expected = max(0, min(100, round(fight0["score"] + (fight["win_rate"] - 0.5) * 40)))
        self.assertLessEqual(abs(fight["score"] - expected), 1)

if __name__ == "__main__":
    unittest.main()
