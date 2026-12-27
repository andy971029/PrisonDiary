"""瀏覽器版膠水層（web/bridge.py）。

bridge 在 Pyodide 裡跑，但它的邏輯跟平台無關：餵一張合成畫面進去，應該跟桌面版
一樣找得到經驗值欄位、讀得出數字。這裡在 CPython 下直接匯入它驗證，省掉開瀏覽器。\n"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
import numpy as np

from mapleexp import testfont
from test_locate import make_screen

WEB = Path(__file__).resolve().parents[1] / "web"
if str(WEB) not in sys.path:
    sys.path.insert(0, str(WEB))

import bridge  # noqa: E402


def rgba_bytes(screen_bgra: np.ndarray) -> bytes:
    """模擬 canvas getImageData：RGBA 順序的連續位元組。"""
    return np.ascontiguousarray(screen_bgra[..., [2, 1, 0, 3]]).tobytes()


class FeedMixin:
    def feed_over_time(self, session: bridge.WebSession, texts: list[str]) -> dict:
        """速率要有時間差才算得出來；合成畫面瞬間餵完，所以讓時鐘每格走 1 秒。"""
        clock = iter(range(1000, 1000 + 10 * len(texts)))
        out: dict = {}
        with mock.patch("mapleexp.vision.reader.time.perf_counter", lambda: float(next(clock))):
            for text in texts:
                out = self.feed(session, text)
        return out

    def feed(self, session: bridge.WebSession, text: str) -> dict:
        screen = make_screen(text)
        h, w = screen.shape[:2]
        session.feed_frame(rgba_bytes(screen), w, h)
        return json.loads(session.tick())


class TestWebSession(FeedMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = testfont.build_template_set()

    def make_session(self) -> bridge.WebSession:
        return bridge.WebSession(templates=self.templates, require_bracket=False)

    def test_rgba_from_canvas_becomes_bgra(self):
        """canvas 給 RGBA、辨識層要 BGRA；換錯通道整條管線都會讀錯色。"""
        capturer = bridge.FrameCapturer()
        pixel = np.array([[[10, 20, 30, 255]]], dtype=np.uint8)    # R G B A
        capturer.set_frame(pixel.tobytes(), 1, 1)
        self.assertEqual(capturer.capture_client().pixels[0, 0].tolist(), [30, 20, 10, 255])

    def test_first_tick_locates_and_reads(self):
        session = self.make_session()
        out = self.feed(session, "623456[12.34%]")
        self.assertTrue(out["located"], out["message"])
        self.assertEqual(out["raw_exp"], "623456[12.34%]")
        self.assertEqual(out["exp_abs"], 623456, out["message"])
        self.assertIsNotNone(out["rect"])
        self.assertEqual(out["frame_size"], [make_screen("1").shape[1], make_screen("1").shape[0]])

    def test_gain_across_ticks_accumulates(self):
        session = self.make_session()
        out = self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]", "624456[12.36%]"])
        self.assertEqual(out["exp_abs"], 624456)
        self.assertEqual(out["state_key"], "active")

    def test_five_stats(self):
        session = self.make_session()
        out = self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]", "624456[12.36%]"])
        stats = out["stats"]
        self.assertTrue(stats["recent_valid"])
        # 第一次增加前的閒置間隔不算活躍時間，所以窗內累計可能少於總累計，但必須與追蹤器一致
        est = session.tracker.snapshot().rates[bridge.RATE_WINDOW_SEC]
        self.assertEqual(stats["recent"], bridge.format_exp(est.exp_gained))
        self.assertEqual(stats["total"], bridge.format_exp(1000))
        rate = session.tracker.snapshot().rates[bridge.RATE_WINDOW_SEC].exp_per_hour
        self.assertEqual(stats["per_hour"], bridge.format_rate(rate))
        self.assertEqual(stats["per_half_hour"], bridge.format_exp(rate / 2))
        self.assertNotEqual(stats["average"], "--")

    def test_idle_threshold_comes_from_the_page(self):
        """經驗停滯多久算閒置是頁面設定的；0 代表永遠不判定閒置。"""
        stalled = ["623456[12.34%]", "623956[12.35%]"] + ["623956[12.35%]"] * 6
        quick = self.make_session()
        quick.set_timing(1, 2)
        self.assertEqual(self.feed_over_time(quick, stalled)["state_key"], "idle")
        never = self.make_session()
        never.set_timing(1, 0)
        self.assertEqual(self.feed_over_time(never, stalled)["state_key"], "active")

    def test_long_interval_still_bridges_a_couple_of_missed_frames(self):
        """10 秒一格時漏讀兩格就差 30 秒，不能被當成長中斷整段捨棄；1 秒一格維持預設。"""
        session = self.make_session()
        session.set_timing(10, 10)
        self.assertGreater(session.cfg.tracker.max_bridge_sec, 30)
        session.set_timing(1, 10)
        self.assertEqual(session.cfg.tracker.max_bridge_sec, 30)

    def test_stats_before_any_gain_are_placeholders(self):
        out = self.feed(self.make_session(), "623456[12.34%]")
        self.assertFalse(out["stats"]["recent_valid"])
        self.assertEqual(out["stats"]["recent"], "--")

    def test_payload_lists_every_read_region(self):
        out = self.feed(self.make_session(), "623456[12.34%]")
        self.assertEqual(set(out["rois"]), {"exp", "level", "job", "name", "map", "meso", "prayer", "coupon"})
        self.assertEqual(out["rois"]["exp"], out["rect"])

    def test_roi_grows_back_after_being_shrunk_by_an_occluder(self):
        """滑鼠遮住欄位時重新定位只會找到一截；遮蔽移開後 ROI 要自己長回來。"""
        session = self.make_session()
        self.feed(session, "623456[12.34%]")
        full = session.cfg.reader.exp_roi
        session.cfg.reader.exp_roi = bridge.Roi(full.anchor, full.dx + 15, full.dy, full.w - 15, full.h)
        session._widen_checked_at = 0.0
        self.feed(session, "623456[12.34%]")
        grown = session.cfg.reader.exp_roi
        self.assertGreaterEqual(grown.w, full.w - 2)
        self.assertEqual(session._current_rect()[2] - session._current_rect()[0], grown.w)

    def test_widen_check_only_searches_near_the_field(self):
        """讀得到時每 10 秒的檢查不能重掃整個畫面下方（瀏覽器裡要一秒多，整頁會卡住）。"""
        session = self.make_session()
        self.feed(session, "623456[12.34%]")
        rect = tuple(session._current_rect())
        calls = []
        real = bridge.locate_exp_field
        session._widen_checked_at = 0.0
        with mock.patch.object(bridge, "locate_exp_field", lambda *a, **kw: calls.append(kw) or real(*a, **kw)):
            self.feed(session, "623456[12.34%]")
        self.assertEqual([tuple(kw.get("near") or ()) for kw in calls], [rect])

    def test_widen_check_never_shrinks_the_roi(self):
        session = self.make_session()
        self.feed(session, "623456[12.34%]")
        before = session.cfg.reader.exp_roi
        session._widen_checked_at = 0.0
        self.feed(session, "623456[12.34%]")
        self.assertEqual(session.cfg.reader.exp_roi, before)

    def test_missing_closing_bracket_pauses_counting(self):
        """綠色的 ] 看不到＝欄位被擋住、資料不齊全，這格不能記進統計。"""
        session = bridge.WebSession(templates=self.templates)      # 預設要求括號
        screen = make_screen("623456[12.34%]")
        h, w = screen.shape[:2]
        session.feed_frame(rgba_bytes(screen), w, h)
        out = json.loads(session.tick())
        self.assertTrue(session.occluded)
        self.assertEqual(out["misses"], 1)
        self.assertIn("]", out["message"])

        left, top, right, bottom = session.rect
        tail = screen[top:bottom, right - 6 : right, :3]
        tail[tail.max(axis=2) > 200] = (60, 220, 90)       # 把 ] 本身染綠（BGR），不破壞字形
        session.feed_frame(rgba_bytes(screen), w, h)
        out = json.loads(session.tick())
        self.assertFalse(session.occluded, out["message"])
        self.assertEqual(out["exp_abs"], 623456, out["message"])

    def green_bracket_screen(self, text: str) -> np.ndarray:
        """合成畫面加上遊戲的綠色 ]（最後一個字元的那幾欄染綠）。"""
        screen = make_screen(text)
        width = testfont.render_mask(text, padding=0).shape[1]
        right = 180 + width                     # make_screen 預設 text_x=180
        tail = screen[262:290, right - 3 : right, :3]
        tail[tail.max(axis=2) > 200] = (60, 220, 90)
        return screen

    def feed_screen(self, session: bridge.WebSession, screen: np.ndarray) -> dict:
        h, w = screen.shape[:2]
        session.feed_frame(rgba_bytes(screen), w, h)
        return json.loads(session.tick())

    def test_shorter_exp_after_levelup_is_not_occluded(self):
        """升級後經驗歸零、數字變短，] 往左移但沒被擋住；不能一直卡在「無法讀取」。"""
        session = bridge.WebSession(templates=self.templates)      # 預設要求括號
        out = self.feed_screen(session, self.green_bracket_screen("1147106[99.99%]"))
        self.assertFalse(session.occluded, out["message"])
        out = self.feed_screen(session, self.green_bracket_screen("1556[0.13%]"))
        self.assertFalse(session.occluded, out["message"])
        self.assertTrue(out["raw_exp"].startswith("1556[0.13%"), out)

    def test_longer_exp_refits_the_roi(self):
        """數字變長、] 跑出 ROI 右邊太遠：連續被當成擋住後重新定位，看得到 ] 就採用。"""
        session = bridge.WebSession(templates=self.templates)
        self.feed_screen(session, self.green_bracket_screen("1556[0.13%]"))
        self.assertFalse(session.occluded)
        screen = self.green_bracket_screen("1147106[99.99%]")
        for _ in range(bridge.RELOCATE_AFTER_MISSES + 1):
            out = self.feed_screen(session, screen)
        self.assertFalse(session.occluded, out["message"])
        self.assertTrue(out["raw_exp"].startswith("1147106[99.99%"), out)

    def test_map_name_is_found_via_minimap_title_then_read(self):
        """小地圖標題列 OCR 成「小地圖」→ 內容區定位 → 指紋穩定換圖 → 名稱 OCR。"""
        from test_identity import make_panel

        screen = make_screen(clutter=False, extra=None)
        screen[:80, :150] = make_panel()[:80, :150]
        screen[4:18, 18:132, :3] = 255                      # 純白標題列
        h, w = screen.shape[:2]
        session = self.make_session()
        session.set_ocr_ready(True)

        def tick() -> dict:
            session.feed_frame(rgba_bytes(screen), w, h)
            return json.loads(session.tick())

        out = tick()
        requests = {req["id"]: req for req in out["ocr"]}
        self.assertIn("title:minimap", requests)
        session.ocr_result("title:minimap", json.dumps([["小地", "小地圖"]] * len(requests["title:minimap"]["images"])))

        requests = {}
        for _ in range(4):                                   # 指紋要連續穩定 3 格才算換圖
            out = tick()
            requests.update({req["id"]: req for req in out["ocr"]})
        self.assertIsNotNone(out["rois"]["map"])
        self.assertTrue(out["map_id"])
        self.assertIn(f"map:{out['map_id']}", requests)

        session.ocr_result(f"map:{out['map_id']}", json.dumps([["戰火之地"], ["沼澤地III"]]))
        self.assertEqual(tick()["map_name"], "戰火之地 · 沼澤地III")

    def test_map_name_snaps_to_the_vocabulary_snapshot(self):
        """OCR 缺字、羅馬數字讀成「川」，都該被清單修回官方名稱。"""
        from test_identity import make_panel

        screen = make_screen(clutter=False, extra=None)
        screen[:80, :150] = make_panel()[:80, :150]
        screen[4:18, 18:132, :3] = 255
        h, w = screen.shape[:2]
        session = self.make_session()
        self.assertEqual(session.set_map_vocab(json.dumps([
            ["1", "戰火之地", "沼澤地Ⅰ"], ["2", "戰火之地", "沼澤地Ⅲ"], ["3", "維多利亞港", "碼頭"],
        ], ensure_ascii=False)), 3)
        session.set_ocr_ready(True)
        out = {}
        for i in range(6):
            session.feed_frame(rgba_bytes(screen), w, h)
            out = json.loads(session.tick())
            for req in out["ocr"]:
                if req["id"] == "title:minimap":
                    session.ocr_result(req["id"], json.dumps([["小地圖"]] * len(req["images"])))
                elif req["id"].startswith("map:"):
                    session.ocr_result(req["id"], json.dumps([["戰火之地"], ["沼澤地川"]]))
        self.assertEqual(out["map_name"], "戰火之地 沼澤地Ⅲ")

    def test_minimap_is_forgotten_when_zone_disappears(self):
        from test_identity import make_panel

        screen = make_screen(clutter=False, extra=None)
        screen[:80, :150] = make_panel()[:80, :150]
        screen[4:18, 18:132, :3] = 255
        h, w = screen.shape[:2]
        session = self.make_session()
        session.set_ocr_ready(True)
        session.feed_frame(rgba_bytes(screen), w, h)
        out = json.loads(session.tick())
        session.ocr_result("title:minimap", json.dumps([["小地圖"]] * len(out["ocr"][0]["images"])))
        session.feed_frame(rgba_bytes(screen), w, h)
        session.tick()
        self.assertIsNotNone(session._minimap_body)
        screen[:80, :150, :3] = 30                           # 面板被關掉
        for _ in range(bridge.MAP_LOST_TICKS):
            session.feed_frame(rgba_bytes(screen), w, h)
            session.tick()
        self.assertIsNone(session._minimap_body)

    def test_payload_before_any_frame_is_safe(self):
        session = self.make_session()
        out = json.loads(session.tick())
        self.assertFalse(out["located"])
        self.assertIsNone(out["frame_size"])

    def test_reset_keeps_roi(self):
        session = self.make_session()
        self.feed(session, "623456[12.34%]")
        rect = session.rect
        session.reset()
        out = self.feed(session, "623456[12.34%]")
        self.assertEqual(session.rect, rect)
        self.assertEqual(out["exp_abs"], 623456, out["message"])

    def test_rect_follows_window_resize(self):
        """視窗縮放後 reader 靠距底部中央的偏移仍讀得到，回報的欄位位置也要跟著換算，
        否則頁面拿舊座標去裁放大圖會是空白。"""
        session = self.make_session()
        self.feed(session, "623456[12.34%]")
        # 同樣距底部中央 (-30, -30) 的位置，只是畫面變小
        small = make_screen("623956[12.35%]", width=320, height=240, text_x=130, text_y=210)
        session.feed_frame(rgba_bytes(small), 320, 240)
        out = json.loads(session.tick())
        self.assertEqual(out["raw_exp"], "623956[12.35%]")
        left, top, right, bottom = out["rect"]
        self.assertTrue(right <= 320 and bottom <= 240, out["rect"])
        self.assertTrue(120 <= left <= 135, out["rect"])


class TestNumeralBars(unittest.TestCase):
    def _line(self, bars: int) -> np.ndarray:
        # 藍底白字：一個漢字的豎筆（距離 3 px）加上間距 4 px 的直槓。
        image = np.zeros((14, 30, 3), np.uint8)
        image[...] = (160, 130, 90)
        image[2:12, 6] = 255
        for i in range(bars):
            image[2:11, 9 + 4 * i: 11 + 4 * i] = 255
        return image

    def test_counts_bars_but_not_the_preceding_stroke(self):
        for bars in (1, 2, 3):
            self.assertEqual(bridge.trailing_numeral_bars(self._line(bars), (0, 14)), bars)

    def test_ocr_single_I_is_corrected_to_the_pixel_count(self):
        from mapleexp.core import mapvocab
        from mapleexp.gamedata import MapRecord, MapVocabulary

        vocab = MapVocabulary(records=tuple(
            MapRecord("107000%d00" % i, "戰火之地", "沼澤地" + n)
            for i, n in enumerate("ⅠⅡⅢ")
        ))
        guess = mapvocab.identify("戰火之地沼澤地I", vocab)
        self.assertEqual(guess.name, "沼澤地Ⅰ")
        self.assertEqual(bridge._fix_numeral(guess, 3, vocab), "戰火之地 沼澤地Ⅲ")
        self.assertIsNone(bridge._fix_numeral(guess, 1, vocab))
        self.assertIsNone(bridge._fix_numeral(guess, 0, vocab))


class FakeZone:
    """只帶 bridge 會用到的欄位；真正的字形切割在 test_identity 驗證。"""

    shape_key = "zone-a"
    digits = [object(), object()]


class TestIdentityOcr(unittest.TestCase):
    """JS 端 OCR 交回結果之後，Python 這邊怎麼採信。"""

    @classmethod
    def setUpClass(cls):
        cls.templates = testfont.build_template_set()

    def make_session(self) -> bridge.WebSession:
        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        self.taught: list[int] = []
        session.level_reader.teach = lambda zone, level: self.taught.append(level) or 0
        return session

    def test_level_needs_every_scale_to_agree(self):
        session = self.make_session()
        session._finish_level(FakeZone(), ["45", "45", "", "45"])
        self.assertEqual(session.level, 45)
        self.assertEqual(self.taught, [45])

    def test_level_majority_is_used_but_not_taught(self):
        """實測 72 在小視窗讀成 72 / 72 / 52 / 22：還不知道等級時採用多數，但不教模板、改成慢慢重試。"""
        session = self.make_session()
        session._finish_level(FakeZone(), ["72", "72", "52", "22"])
        self.assertEqual(session.level, 72)
        self.assertEqual(self.taught, [])
        self.assertEqual(session._level_misses["zone-a"], bridge.OCR_RETRY_LIMIT)

    def test_level_tie_is_rejected_and_counted(self):
        session = self.make_session()
        session._finish_level(FakeZone(), ["45", "46", "45", "46"])
        self.assertIsNone(session.level)
        self.assertEqual(session._level_misses["zone-a"], 1)
        self.assertEqual(self.taught, [])

    def test_split_answer_does_not_change_a_known_level(self):
        session = self.make_session()
        session.level = 45
        session._finish_level(FakeZone(), ["25", "25", "45", "75"])
        self.assertEqual(session.level, 45)
        session._finish_level(FakeZone(), ["46", "46", "48", "16"])
        self.assertEqual(session.level, 46)        # 升一級照樣跟上
        self.assertEqual(self.taught, [])

    def test_level_that_is_not_a_number_is_rejected(self):
        session = self.make_session()
        session._finish_level(FakeZone(), ["4x", "--", "45"])
        self.assertIsNone(session.level)

    def test_truncated_answer_does_not_veto_the_others(self):
        session = self.make_session()
        session._finish_level(FakeZone(), ["45", "5", "45", "45"])
        self.assertEqual(session.level, 45)

    def test_spaced_digits_count_as_an_answer(self):
        """實測 56 在某個倍率讀成 "5 6"，加上 "56" 正好湊滿兩個。"""
        session = self.make_session()
        session._finish_level(FakeZone(), ["6", "56", "6", "5 6"])
        self.assertEqual(session.level, 56)

    def test_level_digit_count_mismatch_is_not_taught(self):
        """切出兩個字形、辨識卻說是三位數：用這個教模板會把錯的字形記起來。"""
        session = self.make_session()
        session._finish_level(FakeZone(), ["145", "145"])
        self.assertEqual(session.level, 145)
        self.assertEqual(self.taught, [])

    def test_newly_learned_glyphs_go_out_once(self):
        """OCR 教會的字形放進 payload 的 learned 給頁面回報；已經會的不再報，送過一次就清掉。"""
        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        four = np.array([[0, 1, 1], [1, 0, 1], [1, 1, 1], [0, 0, 1]], dtype=bool)
        five = np.array([[1, 1, 1], [1, 0, 0], [1, 1, 1], [0, 1, 1]], dtype=bool)
        zone = FakeZone()
        zone.digits = [four, five]
        session._finish_level(zone, ["45", "45"])
        learned = json.loads(session.tick())["learned"]
        self.assertEqual([(g["kind"], g["char"], g["h"], g["w"], g["value"]) for g in learned],
                         [("level", "4", 4, 3, "45"), ("level", "5", 4, 3, "45")])
        self.assertEqual(json.loads(session.tick())["learned"], [])
        session._finish_level(zone, ["45", "45"])
        self.assertEqual(json.loads(session.tick())["learned"], [])

    def test_character_splits_job_and_name(self):
        session = self.make_session()
        session._finish_character({"key": "k"}, [["獵人\n", "獵人\n"], ["卍 弘法 艾 德 卍\n", "卍 弘法 艾\n"]])
        self.assertEqual(session.job, "獵人")
        self.assertEqual(session.character, "卍弘法艾德卍")

    def test_unmatched_job_does_not_overwrite_a_known_one(self):
        session = self.make_session()
        session.job = "獵人"
        session._finish_character({"key": "k"}, [["亂碼亂碼\n"], ["角色\n"]])
        self.assertEqual(session.job, "獵人")
        self.assertEqual(session.character, "角色")

    def test_engine_failure_keeps_previous_identity(self):
        session = self.make_session()
        session.job, session.character = "獵人", "舊名"
        session._finish_character({"key": "k"}, None)
        self.assertEqual((session.job, session.character), ("獵人", "舊名"))

    def test_no_requests_until_js_engine_is_ready(self):
        session = self.make_session()
        session._request_ocr("x", "digits", ["img"], {})
        self.assertEqual(len(session._take_ocr_outbox()), 1)   # 掛號本身不看 ready
        screen = make_screen("623456[12.34%]")
        h, w = screen.shape[:2]
        session.feed_frame(rgba_bytes(screen), w, h)
        out = json.loads(session.tick())
        self.assertEqual(out["ocr"], [])

    def test_same_request_is_not_queued_twice(self):
        session = self.make_session()
        session._request_ocr("x", "digits", ["img"], {})
        session._request_ocr("x", "digits", ["img"], {})
        self.assertEqual(len(session._take_ocr_outbox()), 1)
        session.ocr_result("x", json.dumps(["1"]))     # 結果回來後才能再掛同一件
        session._request_ocr("x", "digits", ["img"], {})
        self.assertEqual(len(session._take_ocr_outbox()), 1)


class TestMapSwitch(FeedMixin, unittest.TestCase):
    """在跟上次不同的地圖拿到經驗就重算：回村莊交任務的大筆經驗不能混進打怪的速率。"""

    @classmethod
    def setUpClass(cls):
        cls.templates = testfont.build_template_set()

    def make_session(self) -> bridge.WebSession:
        return bridge.WebSession(templates=self.templates, require_bracket=False)

    def walk(self, session: bridge.WebSession, steps: list[tuple]) -> list[dict]:
        """依序在 (地圖, 經驗字串) 上各餵一格，時鐘每格走 1 秒。

        地圖寫一個字串時指紋與名稱同名；寫 (指紋, 名稱) 可以分開指定。
        """
        clock = iter(range(1000, 1000 + 10 * len(steps)))
        outs = []
        with mock.patch("mapleexp.vision.reader.time.perf_counter", lambda: float(next(clock))):
            for where, text in steps:
                session.map_id, session.map_name = where if isinstance(where, tuple) else (where, where)
                outs.append(self.feed(session, text))
        return outs

    def test_gain_on_another_map_restarts_from_that_gain(self):
        session = self.make_session()
        outs = self.walk(session, [
            ("A", "623456[12.34%]"), ("A", "623956[12.35%]"), ("A", "624456[12.36%]"),
            ("B", "624956[12.37%]"),
        ])
        self.assertEqual(outs[-2]["totals"]["cum_net"], 1000)
        self.assertEqual(outs[-1]["totals"]["cum_net"], 500)   # 觸發的那筆留著，之前的不算
        self.assertEqual(outs[-1]["epoch"], outs[-2]["epoch"] + 1)
        self.assertEqual(len(outs[-1]["notices"]), 1)

    def test_passing_through_a_map_without_gain_does_not_restart(self):
        session = self.make_session()
        outs = self.walk(session, [
            ("A", "623456[12.34%]"), ("A", "623956[12.35%]"),
            ("B", "623956[12.35%]"), ("A", "624456[12.36%]"),
        ])
        self.assertEqual(outs[-1]["totals"]["cum_net"], 1000)
        self.assertFalse(any(out["notices"] for out in outs))

    def test_unknown_map_does_not_restart(self):
        session = self.make_session()
        outs = self.walk(session, [
            ("A", "623456[12.34%]"), ("A", "623956[12.35%]"),
            ("", "624456[12.36%]"), ("A", "624956[12.37%]"),
        ])
        self.assertEqual(outs[-1]["totals"]["cum_net"], 1500)

    def test_unread_map_name_does_not_restart(self):
        session = self.make_session()
        outs = self.walk(session, [
            (("a", "A"), "623456[12.34%]"), (("a", "A"), "623956[12.35%]"),
            (("b", ""), "624456[12.36%]"), (("a", "A"), "624956[12.37%]"),
        ])
        self.assertEqual(outs[-1]["totals"]["cum_net"], 1500)

    def test_same_map_with_a_new_fingerprint_does_not_restart(self):
        # 同一張圖的指紋會跳（框框偏 1px、半透明底下的場景），名字一樣就是同一張圖。
        session = self.make_session()
        outs = self.walk(session, [
            (("a1", "A"), "623456[12.34%]"), (("a1", "A"), "623956[12.35%]"),
            (("a2", "A"), "624456[12.36%]"), (("a3", "A"), "624956[12.37%]"),
        ])
        self.assertEqual(outs[-1]["totals"]["cum_net"], 1500)
        self.assertFalse(any(out["notices"] for out in outs))

    def test_reread_name_on_the_same_fingerprint_does_not_restart(self):
        session = self.make_session()
        outs = self.walk(session, [
            (("a", "A?"), "623456[12.34%]"), (("a", "A?"), "623956[12.35%]"),
            (("a", "A"), "624456[12.36%]"), (("a", "A"), "624956[12.37%]"),
        ])
        self.assertEqual(outs[-1]["totals"]["cum_net"], 1500)
        self.assertFalse(any(out["notices"] for out in outs))


class TestCharacterSwitch(FeedMixin, unittest.TestCase):
    """換角色：兩隻角色的經驗值沒有關係，接著算會亂跳，所以統計要重新算。"""

    @classmethod
    def setUpClass(cls):
        cls.templates = testfont.build_template_set()

    def make_session(self) -> bridge.WebSession:
        return bridge.WebSession(templates=self.templates, require_bracket=False)

    def test_switching_character_resets_the_stats(self):
        session = self.make_session()
        self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]", "624456[12.36%]"])
        session.job, session.character = "獵人", "舊角色"
        self.assertGreater(session.tracker.snapshot().cum_net, 0)
        session._finish_character({"key": "k2", "break": True}, [["法師\n"], ["新的人\n"]])
        self.assertEqual(session.character, "新的人")
        self.assertEqual(session.tracker.snapshot().cum_net, 0)
        out = self.feed(session, "100[1.00%]")
        self.assertEqual(out["exp_abs"], 100, out["message"])
        self.assertEqual(out["totals"]["cum_net"], 0)
        self.assertEqual(len(out["notices"]), 1)

    def test_other_name_without_the_selection_screen_is_ignored(self):
        """經驗值欄位一直都在（沒經過選角畫面），名牌讀到別的名字多半是被蓋到：不換角色、不歸零。"""
        session = self.make_session()
        self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]"])
        session.job, session.character = "魔導士(冰、雷)", "夜黎"
        session._finish_character({"key": "k2"}, [["法師\n"], ["白色兔子\n"]])
        self.assertEqual(session.character, "夜黎")
        self.assertEqual(session.job, "魔導士(冰、雷)")
        self.assertGreater(session.tracker.snapshot().cum_net, 0)
        self.assertEqual(len(session._take_notices()), 1)

    def test_same_other_name_read_three_times_switches(self):
        session = self.make_session()
        self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]"])
        session.character = "夜黎"
        for key in ("k2", "k3"):
            session._finish_character({"key": key}, [["法師\n"], ["新的人\n"]])
            self.assertEqual(session.character, "夜黎")
        session._finish_character({"key": "k4"}, [["法師\n"], ["新的人\n"]])
        self.assertEqual(session.character, "新的人")
        self.assertEqual(session.tracker.snapshot().cum_net, 0)

    def test_different_misreads_never_add_up(self):
        session = self.make_session()
        session.character = "夜黎"
        for i, name in enumerate(["白色兔子", "卍翔雷一波卍", "黑衣怪客", "白色兔子"]):
            session._finish_character({"key": f"k{i}"}, [["法師\n"], [name + "\n"]])
        self.assertEqual(session.character, "夜黎")

    def test_one_misread_character_does_not_reset(self):
        """同一隻角色重讀時錯一個字，不能把統計歸零。"""
        session = self.make_session()
        self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]"])
        session.character = "卍弘法艾德卍"
        session._finish_character({"key": "k2"}, [["獵人\n"], ["卍弘法艾德出\n"]])
        self.assertGreater(session.tracker.snapshot().cum_net, 0)
        self.assertEqual(session._take_notices(), [])

    def test_exp_bar_returning_waits_for_character_check(self):
        """欄位消失（選角畫面）後回來，先確認角色名才把讀數餵給 tracker。"""
        session = self.make_session()
        self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]"])
        session.set_ocr_ready(True)
        session.character = "舊角色"
        session.tracker._state = bridge.PAUSED
        samples = session.tracker.snapshot().samples
        out = self.feed(session, "100[1.00%]")
        self.assertEqual(out["message"], "確認角色中…")
        self.assertEqual(session.tracker.snapshot().samples, samples)
        session._finish_character({"key": "k2"}, [["法師\n"], ["新的人\n"]])
        out = self.feed(session, "100[1.00%]")
        self.assertEqual(out["exp_abs"], 100, out["message"])
        self.assertEqual(out["totals"]["cum_net"], 0)
        self.assertEqual(out["deaths"], 0)

    def test_character_check_gives_up_when_ocr_never_answers(self):
        session = self.make_session()
        self.feed_over_time(session, ["623456[12.34%]", "623956[12.35%]"])
        session.set_ocr_ready(True)
        session.character = "舊角色"
        session.tracker._state = bridge.PAUSED
        self.feed(session, "624456[12.36%]")
        session._verify_until = 0.0         # 等到逾時
        out = self.feed(session, "624456[12.36%]")
        self.assertEqual(out["exp_abs"], 624456, out["message"])
        self.assertNotEqual(out["message"], "確認角色中…")


if __name__ == "__main__":
    unittest.main()


class TestVersion(unittest.TestCase):
    def test_page_shows_the_package_version(self):
        """標題旁的版本號寫死在 HTML（不用等 Python 載入就看得到），所以要跟套件的版本對得上。"""
        import mapleexp

        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'id="app-version"[^>]*>v' + re.escape(mapleexp.__version__) + "<")


def _mapbook(*maps) -> str:
    return json.dumps({"maps": [
        {"id": i, "street": "島", "name": name, "to": to, "ret": ret} for i, name, to, ret in maps
    ]}, ensure_ascii=False)


class TestMapPlausibility(unittest.TestCase):
    """小地圖讀到的新地圖要接得上原本的圖（兩個傳送點以內、或回村地圖），不然先當作讀錯。"""

    @classmethod
    def setUpClass(cls):
        cls.templates = testfont.build_template_set()

    def make_session(self) -> bridge.WebSession:
        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        # A ─ B ─ C ─ D 一條線，A 的回村地圖是 村
        session.set_map_links(_mapbook(
            (1, "A", [2], 9), (2, "B", [3], 9), (3, "C", [4], 9), (4, "D", [], 9), (9, "村", [], 9),
        ))
        self.see(session, "a", "島 A")
        return session

    @staticmethod
    def see(session, fid: str, name: str) -> None:
        if name:
            session._map_names[fid] = name
        session._seen_map_id = fid
        session._settle_map()

    def test_two_portals_away_is_accepted(self):
        session = self.make_session()
        self.see(session, "c", "島 C")
        self.assertEqual((session.map_id, session.map_name), ("c", "島 C"))

    def test_return_map_is_accepted(self):
        session = self.make_session()
        self.see(session, "v", "島 村")
        self.assertEqual(session.map_name, "島 村")

    def test_far_map_waits_then_is_accepted(self):
        session = self.make_session()
        with mock.patch.object(bridge.time, "monotonic", return_value=100.0):
            self.see(session, "d", "島 D")
        self.assertEqual((session.map_id, session.map_name), ("a", "島 A"))
        self.assertEqual(len(session._take_notices()), 1)
        with mock.patch.object(bridge.time, "monotonic", return_value=100.0 + bridge.MAP_CONFIRM_SEC - 1):
            session._settle_map()
        self.assertEqual(session.map_name, "島 A")
        with mock.patch.object(bridge.time, "monotonic", return_value=100.0 + bridge.MAP_CONFIRM_SEC):
            session._settle_map()
        self.assertEqual((session.map_id, session.map_name), ("d", "島 D"))

    def test_unknown_name_is_held_and_going_back_clears_it(self):
        session = self.make_session()
        self.see(session, "x", "楓之島 菇菇村訓練所入口")
        self.assertEqual(session.map_name, "島 A")
        self.see(session, "a", "")
        self.assertEqual(session._map_candidate, "")
        self.assertEqual(session.map_name, "島 A")

    def test_unread_name_keeps_the_old_map(self):
        session = self.make_session()
        self.see(session, "b", "")
        self.assertEqual((session.map_id, session.map_name), ("a", "島 A"))
        self.see(session, "b", "島 B")
        self.assertEqual((session.map_id, session.map_name), ("b", "島 B"))

    def test_same_name_on_a_new_fingerprint_keeps_the_old_id(self):
        session = self.make_session()
        self.see(session, "a2", "島 A")
        self.assertEqual(session.map_id, "a")

    def test_character_switch_lets_any_map_in(self):
        session = self.make_session()
        session.character = "舊角色"
        session._switch_character("舊角色", "新角色")
        self.see(session, "d", "島 D")
        self.assertEqual(session.map_name, "島 D")
        self.see(session, "a", "島 A")       # 只放行一次：之後照樣檢查（D 走不到 A）
        self.assertEqual(session.map_name, "島 D")

    def test_without_map_data_everything_is_accepted(self):
        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        self.see(session, "a", "島 A")
        self.see(session, "d", "島 D")
        self.assertEqual(session.map_name, "島 D")

    def test_real_mapbook(self):
        """夜黎的紀錄裡，紅光庭園 II 練到一半冒出「菇菇村訓練所入口」：接不上，先當作讀錯。"""
        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        self.assertGreater(session.set_map_links((WEB / "mapbook.json").read_text(encoding="utf-8")), 400)
        near = session._map_near["天空之城 紅光庭園 II"]
        self.assertIn("艾納斯大陸 天空之城", near)          # 回村
        self.assertNotIn("楓之島 菇菇村訓練所入口", near)
        self.assertNotIn("隱密之地 忍耐之林（一層）", near)
        # 炎魔第一階段（含 10-2、16-5 等原本缺 portal 的洞）彼此皆可即時切換
        zk_near = session._map_near["阿杜比斯的任務Ⅰ 10-1區域"]
        self.assertIn("阿杜比斯的任務Ⅰ 10-2區域", zk_near)
        self.assertIn("阿杜比斯的任務Ⅰ 16區域之5", zk_near)
        self.assertIn("阿杜比斯的任務Ⅰ 不知名的廢礦", zk_near)
        self.assertIn("冰原雪域 通往殘暴炎魔之門", zk_near)

    def test_map_name_voting_picks_majority_scale_over_noisy_longer_string(self):
        """多倍率比對投票：兩個倍率都對出 10-2區域，即使第三個倍率多出雜訊字元對到 10-1區域也不會蓋掉。"""
        from mapleexp.gamedata import MapRecord, MapVocabulary

        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        session.map_vocab = MapVocabulary(records=(
            MapRecord("280010100", "阿杜比斯的任務Ⅰ", "10-1區域"),
            MapRecord("280010101", "阿杜比斯的任務Ⅰ", "10-2區域"),
        ))
        session._seen_map_id = "fp102"
        session._finish_map_name(
            {"map_id": "fp102", "bars": 0},
            [["阿杜比斯的任務Ⅰ", "阿杜比斯的任務Ⅰ", "阿杜比斯的任務Ⅰ"], ["10-2區域", "10-2區域", "10-1區域."]],
        )
        self.assertEqual(session._map_names["fp102"], "阿杜比斯的任務Ⅰ 10-2區域")


class TestLevelFloor(unittest.TestCase):
    """等級不會降：這隻角色以前讀到的等級以下的答案都是讀錯。"""

    @classmethod
    def setUpClass(cls):
        cls.templates = testfont.build_template_set()

    def make_session(self) -> bridge.WebSession:
        session = bridge.WebSession(templates=self.templates, require_bracket=False)
        self.taught: list[int] = []
        session.level_reader.teach = lambda zone, level: self.taught.append(level) or 0
        return session

    def test_history_rules_out_lower_answers(self):
        session = self.make_session()
        self.assertEqual(session.set_level_floors(json.dumps({"尼可拉絲麻吉": 71, "壞": "x"})), 1)
        session.character = "尼可拉絲麻吉"
        session._finish_level(FakeZone(), ["72", "72", "52", "22"])
        self.assertEqual(session.level, 72)
        self.assertEqual(self.taught, [72])            # 剔除後剩下的全部一致，照樣教

    def test_floor_only_applies_to_that_character(self):
        session = self.make_session()
        session.set_level_floors(json.dumps({"別人": 71}))
        session.character = "尼可拉絲麻吉"
        session._finish_level(FakeZone(), ["72", "72", "52", "52"])
        self.assertIsNone(session.level)

    def test_everything_below_the_floor_is_a_miss(self):
        session = self.make_session()
        session.set_level_floors(json.dumps({"夜黎": 94}))
        session.character = "夜黎"
        session._finish_level(FakeZone(), ["44", "44", "44", "44"])
        self.assertIsNone(session.level)
        self.assertEqual(session._level_misses["zone-a"], 1)

    def test_level_read_this_time_is_a_floor_too(self):
        session = self.make_session()
        session.level = 45
        session._finish_level(FakeZone(), ["25", "25", "45", "45"])
        self.assertEqual(session.level, 45)
