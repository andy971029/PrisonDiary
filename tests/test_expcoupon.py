"""經驗加倍券：認出 buff 那一排的加倍券、分出 2 倍與 1.5 倍、記下持續多久。

``tests/data/expcoupon_samples.npz`` 是使用者 2026-12-01 給的 16 張 1366x768 實際遊戲畫面
（`.claude/samples/expcoupon/make_fixture.py` 裁出來的）：2 倍券從剩 29 分鐘一路到剩 55 秒（圖示幾乎全灰），
接著 1.5 倍券從 29 分鐘到 4 分鐘。每張只留右上角 buff 那一排附近 110x200，另外附一張背包裡的 2 倍券
（跟 buff 的圖示一模一樣）。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
import numpy as np

from mapleexp.core.expcoupon import LOST_SEC, CouponWatch
from mapleexp.vision import expcoupon

WEB = Path(__file__).resolve().parents[1] / "web"
if str(WEB) not in sys.path:
    sys.path.insert(0, str(WEB))
import bridge  # noqa: E402
from test_web_bridge import rgba_bytes  # noqa: E402

DATA = np.load(Path(__file__).resolve().parent / "data" / "expcoupon_samples.npz")
CROPS, TRUTH, INVENTORY = DATA["crops"], DATA["truth"], DATA["inventory"]


def bgra(bgr: np.ndarray) -> np.ndarray:
    return np.dstack([bgr, np.full(bgr.shape[:2], 255, np.uint8)])


def samples():
    for crop, (anchor, left, top, factor) in zip(CROPS, TRUTH):
        yield bgra(crop), int(anchor), int(left), int(top), float(factor)


class TestFindCoupon(unittest.TestCase):
    def test_every_sample_is_found_with_the_right_factor(self):
        for i, (frame, anchor, left, top, factor) in enumerate(samples()):
            with self.subTest(sample=i):
                found = expcoupon.find(frame, anchor=anchor)
                self.assertIsNotNone(found)
                self.assertEqual((found.left, found.top, found.factor), (left, top, factor))

    def test_the_two_labels_are_far_apart(self):
        for i, (frame, anchor, _l, _t, factor) in enumerate(samples()):
            with self.subTest(sample=i):
                labels = expcoupon.find(frame, anchor=anchor).label_scores
                other = 1.5 if factor == 2.0 else 2.0
                self.assertGreater(labels[factor] - labels[other], 0.45)

    def test_hint_finds_it_again(self):
        for i, (frame, anchor, left, top, _f) in enumerate(samples()):
            with self.subTest(sample=i):
                found = expcoupon.find(frame, hint=(left + 1, top - 1))
                self.assertEqual((found.left, found.top), (left, top))

    def test_icon_at_the_very_top_of_the_frame_needs_no_anchor(self):
        """分享的就是遊戲畫面本身（沒有標題列）：buff 在最上面那一條。"""
        for i, (frame, _a, left, top, factor) in enumerate(samples()):
            with self.subTest(sample=i):
                found = expcoupon.find(frame[top - 1 :])
                self.assertEqual((found.left, found.top, found.factor), (left, 1, factor))

    def test_other_buffs_are_not_coupons(self):
        for i, (frame, anchor, left, top, _f) in enumerate(samples()):
            with self.subTest(sample=i):
                blank = frame.copy()
                blank[top : top + 30, left : left + 30, :3] = 90
                self.assertIsNone(expcoupon.find(blank, anchor=anchor))

    def test_coupon_in_the_inventory_is_ignored(self):
        """背包裡的加倍券跟 buff 的圖示一模一樣：不在 buff 那一排就不算。"""
        frame = np.full((400, 600, 4), 200, np.uint8)
        frame[300 : 300 + INVENTORY.shape[0], 500 : 500 + INVENTORY.shape[1], :3] = INVENTORY
        self.assertIsNone(expcoupon.find(frame))
        self.assertIsNone(expcoupon.find(frame, anchor=40))
        # 同樣的圖示放在 buff 那一排就認得出來（證明上面是位置擋掉的，不是認不出來）
        frame[40 - 6 : 40 - 6 + INVENTORY.shape[0], 500 : 500 + INVENTORY.shape[1], :3] = INVENTORY
        found = expcoupon.find(frame, anchor=40)
        self.assertEqual(found.factor, 2.0)

    def test_icon_cut_by_the_right_edge(self):
        """最右邊的 buff 貼著畫面右緣、少一欄也找得到。"""
        frame, anchor, left, top, factor = next(s for s in samples() if s[2] + 30 == CROPS.shape[2])
        found = expcoupon.find(frame[:, : left + 29], anchor=anchor)
        self.assertEqual((found.left, found.top, found.factor), (left, top, factor))


class TestCouponWatch(unittest.TestCase):
    def test_starts_without_a_coupon(self):
        snap = CouponWatch().snapshot(5.0)
        self.assertEqual((snap.factor, snap.elapsed), (1.0, None))

    def test_counts_from_the_first_frame(self):
        watch = CouponWatch()
        watch.feed(10.0, 2.0)
        watch.feed(11.0, 2.0)
        snap = watch.snapshot(25.0)
        self.assertEqual((snap.factor, snap.elapsed), (2.0, 15.0))

    def test_short_gaps_keep_the_coupon(self):
        watch = CouponWatch()
        watch.feed(10.0, 1.5)
        for t in (11.0, 12.0, 13.0, 14.0):        # 被滑鼠的說明框擋住幾格
            watch.feed(t, None)
        watch.feed(15.0, 1.5)
        self.assertEqual(watch.snapshot(15.0).factor, 1.5)
        self.assertEqual(watch.snapshot(15.0).elapsed, 5.0)

    def test_gone_for_long_enough_ends_it(self):
        watch = CouponWatch()
        watch.feed(10.0, 2.0)
        t = 10.0
        while t < 10.0 + LOST_SEC:
            t += 1.0
            watch.feed(t, None)
        self.assertEqual(watch.snapshot(t).factor, 1.0)
        self.assertIsNone(watch.snapshot(t).elapsed)

    def test_one_missed_frame_at_slow_sampling_does_not_end_it(self):
        """10 秒一張時，一格沒看到已經隔了 10 秒，但還要連續好幾格才算結束。"""
        watch = CouponWatch()
        watch.feed(0.0, 2.0)
        watch.feed(10.0, None)
        watch.feed(20.0, 2.0)
        self.assertEqual(watch.snapshot(20.0).factor, 2.0)

    def test_switching_factor_restarts_the_clock(self):
        watch = CouponWatch()
        watch.feed(0.0, 2.0)
        watch.feed(100.0, 1.5)
        snap = watch.snapshot(130.0)
        self.assertEqual((snap.factor, snap.elapsed), (1.5, 30.0))


class TestBridgeCoupon(unittest.TestCase):
    def tick(self, session, screen, now):
        h, w = screen.shape[:2]
        with mock.patch("bridge.time.monotonic", lambda: now):
            session.feed_frame(rgba_bytes(screen), w, h)
            return json.loads(session.tick())

    def screen(self, index: int) -> np.ndarray:
        """遊戲畫面最上面那一條放第 index 張樣本的 buff 那一排。"""
        frame, _a, _l, top, _f = list(samples())[index]
        screen = np.full((720, 1280, 4), 60, np.uint8)
        band = frame[top - 1 : top + 40]
        screen[: band.shape[0], 1280 - band.shape[1] :] = band
        return screen

    def test_payload_reports_factor_and_duration(self):
        session = bridge.WebSession(require_bracket=False)
        out = self.tick(session, np.full((720, 1280, 4), 60, np.uint8), 5.0)
        self.assertEqual(out["coupon"]["factor"], 1.0)
        self.assertIsNone(out["rois"]["coupon"])
        out = self.tick(session, self.screen(0), 10.0)
        self.assertEqual(out["coupon"]["factor"], 2.0)
        self.assertEqual(out["coupon"]["read"]["factor"], 2.0)
        self.assertIsNotNone(out["rois"]["coupon"])
        out = self.tick(session, self.screen(1), 70.0)
        self.assertEqual((out["coupon"]["factor"], out["coupon"]["elapsed"]), (2.0, 60.0))
        out = self.tick(session, self.screen(12), 80.0)        # 換成 1.5 倍
        self.assertEqual((out["coupon"]["factor"], out["coupon"]["elapsed"]), (1.5, 0.0))


if __name__ == "__main__":
    unittest.main()
