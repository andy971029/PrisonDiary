"""經驗加倍券：現在是幾倍、從什麼時候開始的。

每格由 ``vision/expcoupon.py`` 告訴我們畫面上有沒有加倍券的圖示、認出來是幾倍。這裡只負責
「圖示短暫看不到（被滑鼠的說明框、特效擋住）不算結束」：連續好幾格、一段時間都看不到才當作沒有加倍。
倍率換了（2 倍用完接著吃 1.5 倍）就從那一格重新起算。

用了多久是頁面照「活躍時間」累計進每一段紀錄（``boost15Sec``、``boost2Sec``），這裡不記總和。
"""

from __future__ import annotations

from dataclasses import dataclass

# 看不到圖示要連續這麼多格、而且這麼久，才當作加倍結束了。
LOST_TICKS = 3
LOST_SEC = 8.0
# 支援的倍率（其他值一律當作沒有加倍）。
FACTORS = (1.5, 2.0)


@dataclass(frozen=True)
class CouponSnapshot:
    factor: float           # 1.0 是沒有加倍
    elapsed: float | None   # 這個倍率已經持續多久（秒）；沒有加倍是 None


class CouponWatch:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.factor = 1.0
        self._since: float | None = None
        self._last_seen: float | None = None
        self._misses = 0

    def feed(self, now: float, factor: float | None) -> None:
        """每格呼叫一次。``factor`` 是這格認出來的倍率；沒看到圖示（或認不出倍率）是 None。"""
        if factor in FACTORS:
            if factor != self.factor:
                self.factor = float(factor)
                self._since = now
            self._last_seen = now
            self._misses = 0
            return
        if self.factor == 1.0:
            return
        self._misses += 1
        if self._misses >= LOST_TICKS and now - self._last_seen >= LOST_SEC:
            self.reset()

    def snapshot(self, now: float) -> CouponSnapshot:
        if self._since is None:
            return CouponSnapshot(1.0, None)
        return CouponSnapshot(self.factor, max(0.0, now - self._since))
