"""遊戲介面放大成非整數倍（例如 3840x2160 的設定顯示成 2560x1440、介面 ×1.25）時照樣辨識。

這種畫面不是整張一起放大：每個字、每個圖示各自放大、各自對齊，一像素粗的筆畫有的變成一像素、
有的變成兩像素，而且每個字重複的是哪一欄都不一樣。整張縮回原大小總有幾個字被縮壞，所以經驗值
直接在原尺寸的畫面上用「展開」的字形比，其他東西在縮小的畫面上找位置、回原尺寸的畫面上讀
（``vision/uiscale.py``）。

``data/ui_scaled_status_2560.npz`` 是回報 UFC633（2560x1440，介面 ×1.25）最下面那一段：
狀態列＋上面一點場景，角色名、職業那一塊塗掉了；上面補一片灰，大小與位置跟原圖一樣。
其他的樣本（祈禱、加倍券、楓幣）是原生大小的，這裡照「每個字各自對齊」的方式放大來測。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import helpers  # noqa: F401
import numpy as np

from mapleexp.autosetup import builtin_templates_path
from mapleexp.vision import expcoupon, meso, prayer, scaling, uiscale
from mapleexp.vision.locate import locate_exp_field
from mapleexp.vision.templates import TemplateSet

WEB = Path(__file__).resolve().parents[1] / "web"
if str(WEB) not in sys.path:
    sys.path.insert(0, str(WEB))

import bridge  # noqa: E402
import test_meso  # noqa: E402
import test_prayer  # noqa: E402
from test_scaling import rgba_bytes  # noqa: E402

DATA = Path(__file__).resolve().parent / "data"
EXP_TEXT = "1338450[26.19%]"
SCALES = (1.25, 1.5, 1.875)
# 每個字（圖示）各自放大時，從哪一點開始取：第一個字、第二個字各一組 (x, y)。
PHASES = (((0.0, 0.0), (0.5, 0.25)), ((0.75, 0.5), (0.25, 0.75)))


def ufc633_screen() -> np.ndarray:
    data = np.load(DATA / "ui_scaled_status_2560.npz")
    strip, top, height = data["strip"], int(data["top"]), int(data["height"])
    rgb = np.full((height, strip.shape[1], 3), (150, 160, 180), dtype=np.uint8)
    rgb[top:] = strip
    bgra = np.empty(rgb.shape[:2] + (4,), dtype=np.uint8)
    bgra[..., :3] = rgb[..., ::-1]
    bgra[..., 3] = 255
    return bgra


def upscale(image: np.ndarray, scale: float, phase=(0.0, 0.0)) -> np.ndarray:
    """最近鄰放大；``phase`` 是從哪一點開始取（不同的起點，重複的就是不同的欄、列）。"""
    h, w = image.shape[:2]
    ys = np.minimum(h - 1, np.floor((np.arange(int(h * scale)) + phase[1]) / scale).astype(int))
    xs = np.minimum(w - 1, np.floor((np.arange(int(w * scale)) + phase[0]) / scale).astype(int))
    return image[ys][:, xs]


def shrink(image: np.ndarray, width: int, height: int) -> np.ndarray:
    h, w = image.shape[:2]
    return scaling.resample(image, scaling.View(0.0, 0.0, float(w), float(h), width, height))


def feed(session: bridge.WebSession, bgra: np.ndarray) -> dict:
    h, w = bgra.shape[:2]
    session.feed_frame(rgba_bytes(bgra), w, h)
    return json.loads(session.tick())


class TestMeasure(unittest.TestCase):
    def test_measures_ufc633(self):
        bar = uiscale.measure(ufc633_screen())
        self.assertIsNotNone(bar)
        self.assertAlmostEqual(bar.scale, 1.25, delta=0.01)
        self.assertEqual(bar.y, 1388)

    def test_whole_frame_upscale_is_measured_too(self):
        data = np.load(DATA / "scaled_status_2560.npz")
        strip = data["strip"]
        frame = np.zeros((int(data["height"]), strip.shape[1], 4), dtype=np.uint8)
        frame[int(data["top"]):, :, :3] = strip[..., ::-1]
        self.assertAlmostEqual(uiscale.measure(frame).scale, 2560 / 1366, delta=0.01)

    def test_flat_frame_has_no_bar(self):
        self.assertIsNone(uiscale.measure(np.full((1080, 1920, 4), 90, dtype=np.uint8)))


class TestExpand(unittest.TestCase):
    def test_each_native_pixel_becomes_floor_or_ceil_pixels(self):
        mask = np.eye(5, dtype=bool)
        variants = uiscale.expand(mask, 1.25)
        self.assertGreater(len(variants), 1)
        for variant in variants:
            self.assertIn(variant.shape, ((6, 6), (6, 7), (7, 6), (7, 7)))     # 5 x 1.25 = 6.25
            self.assertEqual(int(variant.any(axis=1).sum()), variant.shape[0])    # 每一列都還有筆畫

    def test_layered_templates_learn_only_their_own(self):
        base = meso.seed_templates()
        layered = uiscale.LayeredTemplates(base, 1.25)
        self.assertTrue(layered)        # 還沒學任何字形，也不是「沒有模板」
        glyph = np.ones((11, 6), dtype=bool)
        self.assertTrue(layered.add("7", glyph))
        self.assertEqual(len(layered.own), 1)
        self.assertEqual(len(base), 10)


class TestReadExp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = TemplateSet.load(builtin_templates_path())
        cls.screen = ufc633_screen()

    def test_native_templates_do_not_read_it(self):
        self.assertIsNone(locate_exp_field(self.screen, self.templates))

    def test_no_uniform_resample_reads_it(self):
        """整張縮回去讀不到：這就是要修的問題。"""
        self.assertIsNone(scaling.find_view(self.screen, self.templates, scale=1.25))

    def test_scaled_templates_read_the_raw_frame(self):
        bar = uiscale.measure(self.screen)
        scaled = uiscale.ScaledTemplates(self.templates, bar.scale, bar.region(self.screen.shape[0]))
        found = locate_exp_field(self.screen, scaled)
        self.assertIsNotNone(found)
        self.assertEqual(found.text, EXP_TEXT)


class TestBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = TemplateSet.load(builtin_templates_path())
        cls.screen = ufc633_screen()

    def test_reads_exp_and_reports_the_ui_scale(self):
        session = bridge.WebSession(templates=self.templates)
        out = feed(session, self.screen)
        self.assertTrue(out["located"], out["message"])
        self.assertEqual(out["exp_abs"], 1338450)
        self.assertAlmostEqual(out["exp_pct"], 26.19)
        self.assertAlmostEqual(out["ui_scale"], 1.25, delta=0.01)
        self.assertIsNone(out["view"])                  # 頁面照樣送原尺寸的畫面
        self.assertTrue(any("放大" in n for n in out["notices"]))
        out = feed(session, self.screen)
        self.assertEqual(out["exp_abs"], 1338450)
        # 框都是原尺寸畫面上的座標（頁面拿它在原始畫面上裁）。
        self.assertEqual(out["rois"]["exp"], [1466, 1396, 1583, 1410])

    def test_level_is_read_on_the_raw_frame_and_not_reported(self):
        """等級方塊在縮小的畫面上找、數字在原尺寸上切；OCR 教的字形只留在這個倍率用，不回報。"""
        session = bridge.WebSession(templates=self.templates)
        session.set_ocr_ready(True)
        out = feed(session, self.screen)
        level = [o for o in out["ocr"] if o["id"].startswith("level:")]
        self.assertEqual(len(level), 1)
        session.ocr_result(level[0]["id"], json.dumps(["87"] * len(level[0]["images"])))
        self.assertEqual(session.level, 87)
        self.assertEqual(len(session.level_reader.templates), 0)    # 原生的那一組沒被教到
        out = feed(session, self.screen)
        self.assertEqual(out["learned"], [])
        self.assertFalse([o for o in out["ocr"] if o["id"].startswith("level:")])   # 之後走模板
        self.assertEqual(session.level, 87)

    def test_source_change_drops_ui_mode(self):
        session = bridge.WebSession(templates=self.templates)
        feed(session, self.screen)
        session.source_changed()
        self.assertIsNone(session.ui)
        self.assertIsNone(session.reader)


def split_upscale(pixels: np.ndarray, scale: float, phases, cut: float) -> np.ndarray:
    """第一個字跟第二個字各自放大：``cut``（原生欄）以右用第二組起點。"""
    first, second = upscale(pixels, scale, phases[0]), upscale(pixels, scale, phases[1])
    out = first.copy()
    edge = int(round(cut * scale))
    out[:, edge:] = second[:, edge:]
    return out


class TestPrayer(unittest.TestCase):
    def test_reads_every_real_sample_at_every_scale(self):
        cut = test_prayer.SAMPLE_ICON[0] + prayer.SECOND_DIGIT_COL - 0.5
        for scale in SCALES:
            for phases in PHASES:
                for frame in test_prayer.real_frames(SECONDS) + test_prayer.real_frames(MINUTES):
                    raw = split_upscale(frame["pixels"], scale, phases, cut)
                    icon = (test_prayer.SAMPLE_ICON[0] * scale - phases[0][0],
                            test_prayer.SAMPLE_ICON[1] * scale - phases[0][1])
                    with self.subTest(scale=scale, phases=phases, value=frame["value"]):
                        read = prayer.read_timer(raw, icon, scale)
                        self.assertEqual((read.kind, read.value), (frame["kind"], frame["value"]))

    def test_locates_and_reads_a_scaled_screen(self):
        for scale in SCALES:
            for seconds in (7, 33, 58):
                screen = upscale(test_prayer.make_screen((1180, 1), seconds=seconds), scale, (0.6, 0.3))
                native = shrink(screen, 1280, 720)
                found = prayer.find_icon(native)
                with self.subTest(scale=scale, seconds=seconds):
                    self.assertIsNotNone(found)
                    locked = prayer.locate_scaled(screen, (found[0] * scale, found[1] * scale), scale)
                    self.assertIsNotNone(locked)
                    read = prayer.read_timer(screen, locked[:2], scale)
                    self.assertEqual((read.kind, read.value), (SECONDS, seconds))

    def test_hint_reuses_the_phases(self):
        screen = upscale(test_prayer.make_screen((1180, 1), seconds=41), 1.25, (0.2, 0.9))
        locked = prayer.locate_scaled(screen, (1180 * 1.25, 1.25), 1.25)
        first = prayer.read_timer(screen, locked[:2], 1.25)
        again = prayer.read_timer(screen, locked[:2], 1.25, hint=first.phases)
        self.assertEqual((again.value, again.phases), (41, first.phases))

    def test_nothing_there(self):
        screen = upscale(test_prayer.make_screen(None), 1.25)
        self.assertIsNone(prayer.locate_scaled(screen, (1180 * 1.25, 1.25), 1.25))


class TestCoupon(unittest.TestCase):
    def test_factor_is_read_on_the_raw_frame(self):
        data = np.load(DATA / "expcoupon_samples.npz")
        for scale in SCALES:
            for phase in ((0.0, 0.0), (0.5, 0.25), (0.25, 1.0)):
                for i, (crop, (anchor, _l, _t, factor)) in enumerate(zip(data["crops"], data["truth"])):
                    bgra = np.dstack([crop, np.full(crop.shape[:2], 255, np.uint8)])
                    raw = upscale(bgra, scale, phase)
                    native = shrink(raw, crop.shape[1], crop.shape[0])
                    with self.subTest(scale=scale, phase=phase, sample=i):
                        found = expcoupon.find(native, anchor=int(anchor), min_score=expcoupon.SCALED_FIND_SCORE)
                        self.assertIsNotNone(found)
                        read = expcoupon.read_scaled(raw, found, raw.shape[1] / crop.shape[1])
                        self.assertIsNotNone(read)
                        self.assertEqual(read.factor, float(factor))

    def test_low_threshold_does_not_invent_a_coupon(self):
        for seed in range(10):
            raw = upscale(test_prayer.make_screen((1180, 1), seconds=33, seed=seed), 1.25)
            native = shrink(raw, 1280, 720)
            found = expcoupon.find(native, min_score=expcoupon.SCALED_FIND_SCORE)
            if found is not None:
                self.assertIsNone(expcoupon.read_scaled(raw, found, 1.25))


class TestMeso(unittest.TestCase):
    def test_box_on_the_native_frame_digits_on_the_raw_frame(self):
        for scale in SCALES:
            reader = meso.MesoReader(uiscale.LayeredTemplates(meso.seed_templates(), scale))
            for text in ("1,396,576", "47,890", "0", "9,876,543,210"):
                for phase in ((0.0, 0.0), (0.75, 0.6)):
                    raw = upscale(test_meso.make_screen(text, at=(603, 211)), scale, phase)
                    native = shrink(raw, 1280, 720)

                    def cut(rect):
                        return meso.cut_zone(raw, uiscale.inner_rect(rect, scale, raw.shape[1], raw.shape[0]))

                    with self.subTest(scale=scale, text=text, phase=phase):
                        rect = meso.find_meso_box(native, cut=cut)
                        self.assertIsNotNone(rect)
                        self.assertEqual(reader.read_templates(cut(rect)), int(text.replace(",", "")))


SECONDS, MINUTES = prayer.SECONDS, prayer.MINUTES

if __name__ == "__main__":
    unittest.main()
