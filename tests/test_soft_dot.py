"""百分比的小數點認不出來時，經驗值照樣讀得出來。

``data/exp_soft_dot.npz`` 是回報 #RLQP7P、#4NLYXR（1920x1200，v0.59.4）附的經驗值裁切圖的灰階。
那台電腦畫出來的小數點不是整齊的 2x2：右上那一格只有 146，二值化後剩三格，跟內建的 ``.``
比 IoU 只有 0.75，認成 ``?``，以前一個 ``?`` 就整格「無法讀取」（60.70%、61.10% 起一路讀不到）。
但百分比固定是兩位小數、不超過 100%，那個位置除了小數點不會是別的，絕對值也完整，所以照讀。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import helpers  # noqa: F401
import numpy as np

from mapleexp.autosetup import builtin_templates_path
from mapleexp.config import ReaderConfig, Roi
from mapleexp.core.reading import parse_exp_text, repair_unresolved
from mapleexp.vision.reader import StatusReader
from mapleexp.vision.templates import TemplateSet
from mapleexp.win32.capture import Frame

DATA = Path(__file__).resolve().parent / "data" / "exp_soft_dot.npz"

EXPECTED = {
    "RLQP7P": (1647797, 61.17),
    "_4NLYXR": (1635257, 60.71),
}


class CropCapturer:
    """不管 ROI，一律回傳同一張裁切圖。"""

    def __init__(self, luma: np.ndarray) -> None:
        self.pixels = np.dstack([luma, luma, luma, np.full_like(luma, 255)])

    def capture_roi(self, roi: Roi) -> Frame:
        return Frame(pixels=self.pixels, backend="test")


class TestSoftDotReports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.templates = TemplateSet.load(builtin_templates_path())
        cls.data = np.load(DATA)

    def test_reads_exp_when_the_dot_is_unreadable(self):
        for name, (exp_abs, exp_pct) in EXPECTED.items():
            for threshold in (126, 150):
                with self.subTest(report=name, threshold=threshold):
                    config = ReaderConfig(exp_roi=Roi(w=93, h=11), threshold=threshold)
                    reading = StatusReader(CropCapturer(self.data[name]), config, self.templates).read()
                    self.assertTrue(reading.ok, reading.reason)
                    self.assertEqual(reading.exp_abs, exp_abs)
                    self.assertAlmostEqual(reading.exp_pct, exp_pct)
                    if threshold == 150:              # 126 時偏暗的那一角也算進去，小數點本來就讀得到
                        self.assertIn("?", reading.raw_exp)   # 診斷看得到哪一格沒認出來


class TestRepairUnresolved(unittest.TestCase):
    def test_unknown_glyph_at_the_dot_is_the_dot(self):
        for raw, pct in (("1635257[60?71%]", 60.71), ("123[5?00%]", 5.0), ("9[100?00%]", 100.0)):
            with self.subTest(raw=raw):
                self.assertEqual(parse_exp_text(repair_unresolved(raw)), (int(raw.split("[")[0]), pct))

    def test_unknown_digit_in_percent_drops_only_the_percent(self):
        for raw in ("1635257[6?.71%]", "1635257[60.7?%]", "1635257[60?7%]", "1635257[60??71%]"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_exp_text(repair_unresolved(raw)), (1635257, None))

    def test_unknown_glyph_in_the_absolute_value_is_not_guessed(self):
        for raw in ("16352?7[60.71%]", "16352?7[60?71%]", "16352?7"):
            with self.subTest(raw=raw):
                self.assertIsNone(repair_unresolved(raw))

    def test_clean_text_is_untouched(self):
        self.assertEqual(repair_unresolved("1635257[60.71%]"), "1635257[60.71%]")


if __name__ == "__main__":
    unittest.main()
