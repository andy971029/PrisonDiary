"""經驗加倍券：畫面右上角的 buff 圖示，有沒有、倍率是多少。

只回答「現在有沒有開加倍、幾倍」，不讀剩餘時間（不做倒數）。用了多久由頁面照活躍時間累計。

兩種券（2 倍、1.5 倍）的圖示一樣是天藍底、白色的鳥，只有右上角的倍率字樣「※2」「※1.5」不同。
所以分兩步：

1. **找圖示**：用兩張圖示共同的部分（避開右上角的字樣與左下角的剩餘時間數字）當模板，
   沿用祈禱的找法（``vision/prayer.py`` 的 ``find_icon``：每列各自正規化，灰掉也對得上；
   上次的位置 → 上次那一列 → 最上面一排 → 隔一陣子到畫面上半部大範圍找）。
2. **認倍率**：在找到的位置，拿右上角那一塊分別跟兩種字樣比，取比較像的，而且要明顯比較像。

模板取自 1366x768 的實際遊戲畫面（使用者提供的截圖，原生解析度）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import prayer, uiscale
from .preprocess import to_luma

# 2 倍券、全彩（剩 29 分鐘）的亮度，每格 = 亮度 // 16，30x30（跟祈禱圖示一樣大）。
TEMPLATE_X2 = (
    "f0cccccccccccccccccccccccccc0f",
    "0cffffffffffffffffffffffffffc0",
    "cffaaaaaaaaaaacdddcdddd22222fa",
    "cfaaaaaaaaaaaad222d222d2fff2fa",
    "cfaaaaaaacaaaad2f222f2d222f2fa",
    "cfaaaaaaaaaaaae22d2d22e222d2fa",
    "cfaaaaaaaaaaaaef22d22dd2ddd2fa",
    "cfaaaacaaaaaacf2292922d2d222fa",
    "cfaaacfcaaaacff2922292e29222fa",
    "cfaaacffccaacff222e222f29992fa",
    "cfaaacffffcacfffffddeff22222fa",
    "cfaaaacffffccfffffccffffedddfa",
    "cf9c99cfffffffffffffffffc999fa",
    "cf99999cfffffffffffffffc9999fa",
    "cf99999bfffffffffffffffb9999fa",
    "cf88888bffffffffffffffb8888bfa",
    "cf888888bfffffffffffffb88888fa",
    "cf77777aaafffffffffffaa77777fa",
    "cf6699afeeeefffffffffffaaa77fa",
    "b93578a99778afffffffffffffa6fa",
    "bdedfd68eefe8dfffffffffff966fa",
    "b9722f58e35eabfffffffff99666fa",
    "bd641f59c22ba5fff99999966666fa",
    "cf655f37e33db39f966666666666fa",
    "cf44d923bfccb39f966666666666fa",
    "ca4bc343321b949ff96666966666fa",
    "98bd3232615f559ff96666666666fa",
    "cdffffd7eff9366996666666666ffa",
    "066335757678cfffffffffffffffa0",
    "f0aaaaaa999aaaaaaaaaaaaaaaaa0f",
)
# 1.5 倍券、全彩（剩 29 分鐘）。
TEMPLATE_X15 = (
    "f0cccccccccccccccccccccccccc0f",
    "0cffffffffffffffffffffffffffc0",
    "cffdddddddeeeeeeeee333e33333fa",
    "cfdddddddde333e333e3f3e3fff3fa",
    "cfdddddddee3f333f3e3f3e3f333fa",
    "cfdddddddde33f3f33e3f3f3f333fa",
    "cfddddddddee33f33fe3f3e3fff3fa",
    "cfddddeddde33e3e33f3f33333f3fa",
    "cfdddefedde3e333e3f3e3f333e3fa",
    "cfdddeffeee333f333f3e3e3eee3fa",
    "cfccceffffeefffffff333333333fa",
    "cfcccceffffeefffffeffffffeeefa",
    "cfbebbefffffffffffffffffebbbfa",
    "cfbbbbbefffffffffffffffebbbbfa",
    "cfbbbbbefffffffffffffffebbbbfa",
    "cfbbbbbeffffffffffffffebbbbefa",
    "cfbbbbbbefffffffffffffebbbbbfa",
    "cfaaaaadddfffffffffffddaaaaafa",
    "cf99bbcfeeeefffffffffffcccaafa",
    "b95678a99778afffffffffffffc9fa",
    "bdeefe68eefe8dfffffffffffd99fa",
    "b9823f68e35eabfffffffffdd999fa",
    "bd962f59d33cb7fffdddddd99999fa",
    "cf976f38e33dc4dfd99999999999fa",
    "cf65da45cfdcb4dfd99999999999fa",
    "ca5cc565531c96dffd9999d99999fa",
    "98bd3353725f67dffd9999999999fa",
    "cdffffe9fffa599dd9999999999ffa",
    "066335757678cfffffffffffffffa0",
    "f0aaaaaa999aaaaaaaaaaaaaaaaa0f",
)


def _array(rows) -> np.ndarray:
    return np.array([[int(c, 16) * 16 + 8 for c in row] for row in rows], dtype=np.float32)


X2, X15 = _array(TEMPLATE_X2), _array(TEMPLATE_X15)
ICON_H, ICON_W = prayer.ICON_H, prayer.ICON_W
assert X2.shape == X15.shape == (ICON_H, ICON_W)

# 倍率字樣所在的那一塊（列 2～11、欄 10～29）。找圖示時不看，認倍率時只看它。
LABEL_ROWS = (2, 12)
LABEL_COLS = (10, ICON_W)
# 左下角的剩餘時間數字（白色分鐘、黃色秒數）每格都在變，找圖示時不看。
DIGIT_FROM_ROW, DIGIT_COLS = 19, 15


def _body_cols(r: int) -> tuple[int, int]:
    if LABEL_ROWS[0] <= r < LABEL_ROWS[1]:
        return 0, LABEL_COLS[0]
    if r >= DIGIT_FROM_ROW:
        return DIGIT_COLS, ICON_W
    return 0, ICON_W


# 兩張的共同部分取平均當模板：鳥的輪廓一樣，只有底色深淺略有不同，每列正規化後就抵消了。
_BODY_PLAN = prayer.make_plan((X2 + X15) / 2, _body_cols)
_LABEL_PLANS = {
    factor: prayer.make_plan(template, lambda r: LABEL_COLS)
    for factor, template in ((2.0, X2), (1.5, X15))
}
# 每列正規化的相關係數門檻：圖示本體至少這麼像才算找到；字樣至少這麼像、而且比另一種高出這麼多才認。
MATCH_MIN_SCORE = 0.6
# 介面放大時，縮成原生大小的畫面上圖示會被縮壞一點：門檻放低先找，再回原尺寸畫面確認（``read_scaled``）。
SCALED_FIND_SCORE = 0.4
LABEL_MIN_SCORE = 0.5
LABEL_MIN_MARGIN = 0.15
# 小地圖跟 buff 都貼著遊戲畫面的頂端：實測（1366x768）buff 圖示上緣在小地圖標題列上緣往上 4 個像素，
# 也就是內容區（標題列底下）上緣往上 18 個像素。上下各容許這麼多。
MINIMAP_TO_ICON = 18
ANCHOR_SLACK = 12
# 最右邊那個 buff 貼著遊戲畫面的右緣，畫面若剛好切在那裡會少一兩欄；右緣外補這麼多欄再找。
EDGE_PAD = 3


@dataclass(frozen=True)
class CouponRead:
    left: int
    top: int
    score: float                # 圖示本體多像
    factor: float | None        # 2.0、1.5；認不出倍率是 None
    label_scores: dict          # {倍率: 字樣多像}


def _label_score(luma: np.ndarray, left: int, top: int, factor: float) -> float:
    """``(left, top)`` 這個位置的字樣跟 ``factor`` 那種券有多像（-1～1）。"""
    patch = luma[top : top + ICON_H, left : left + ICON_W]
    if patch.shape != (ICON_H, ICON_W):
        return -1.0
    rows = [p for p in _LABEL_PLANS[factor] if LABEL_ROWS[0] <= p[0] < LABEL_ROWS[1]]
    scores = prayer.score_map(patch, rows)
    return float(scores[0, 0]) if scores.size else -1.0


def expected_top(minimap_body_top: int) -> int:
    """小地圖內容區的上緣 → buff 那一排圖示的上緣。"""
    return minimap_body_top - MINIMAP_TO_ICON


def _luma(frame: np.ndarray, x0: int, x1: int, y0: int, y1: int) -> np.ndarray:
    """這一塊的亮度；超出畫面右緣的部分（最多 ``EDGE_PAD`` 欄）用最右邊那一欄補。"""
    width = frame.shape[1]
    luma = to_luma(frame[y0:y1, x0 : min(width, x1)])
    extra = min(EDGE_PAD, x1 - width)
    return np.pad(luma, ((0, 0), (0, extra)), mode="edge") if extra > 0 and luma.size else luma


def _search(frame: np.ndarray, x0: int, x1: int, y0: int, y1: int,
            min_score: float = MATCH_MIN_SCORE) -> tuple[int, int, float] | None:
    height, width = frame.shape[:2]
    x0, x1, y0, y1 = max(0, x0), min(width + EDGE_PAD, x1), max(0, y0), min(height, y1)
    if x1 - x0 < ICON_W or y1 - y0 < ICON_H:
        return None
    return prayer.best_match(_luma(frame, x0, x1, y0, y1), x0, y0, _BODY_PLAN, min_score)


def find(frame: np.ndarray, hint: tuple[int, int] | None = None,
         anchor: int | None = None, min_score: float = MATCH_MIN_SCORE) -> CouponRead | None:
    """找畫面上的經驗加倍券圖示，認出倍率。沒有圖示回傳 None。

    背包裡的加倍券跟 buff 的圖示一模一樣（連黑框都一樣），所以**不做大範圍搜尋**，只在 buff 那一排找：

    * ``hint``：上一格的位置，先看附近。
    * ``anchor``：buff 那一排圖示的上緣（由小地圖的位置推出來，``expected_top``）。分享的畫面含
      標題列時，buff 不在畫面最上面，靠它找；上下差一點也找得到。
    * 都沒有就只看畫面最上面那一條（分享的就是遊戲畫面本身時，buff 就在那裡）。背包的格子離視窗頂端
      至少六十個像素，不會出現在這裡。

    ``min_score``：圖示本體至少要這麼像（介面放大時用 ``SCALED_FIND_SCORE``，再交給 ``read_scaled`` 確認）。
    """
    height, width = frame.shape[:2]
    found = None
    if hint is not None:
        left, top = hint
        found = _search(frame, left - prayer.TRACK_RADIUS, left + ICON_W + prayer.TRACK_RADIUS,
                        top - prayer.TRACK_RADIUS, top + ICON_H + prayer.TRACK_RADIUS, min_score)
    x0 = int(width * (1 - prayer.SEARCH_RIGHT_FRACTION))
    if found is None and anchor is not None:
        found = _search(frame, x0, width + EDGE_PAD, anchor - ANCHOR_SLACK, anchor + ICON_H + ANCHOR_SLACK,
                        min_score)
    if found is None:
        found = _search(frame, x0, width + EDGE_PAD, 0, prayer.SEARCH_ROWS, min_score)
    if found is None:
        return None
    left, top, score = found
    return _read_labels(_luma(frame, left, left + ICON_W, top, top + ICON_H), left, top, score)


def _read_labels(luma: np.ndarray, left: int, top: int, score: float) -> CouponRead:
    labels = {f: round(_label_score(luma, 0, 0, f), 3) for f in _LABEL_PLANS}
    (best, s1), (_, s2) = sorted(labels.items(), key=lambda kv: -kv[1])
    factor = best if s1 >= LABEL_MIN_SCORE and s1 - s2 >= LABEL_MIN_MARGIN else None
    return CouponRead(left, top, score, factor, labels)


def _body_score(pixels: np.ndarray) -> float:
    return float(prayer.score_map(to_luma(pixels.astype(np.uint8)), _BODY_PLAN)[0, 0])


def read_scaled(source: np.ndarray, found: CouponRead, scale: float) -> CouponRead | None:
    """遊戲介面放大時（``vision/uiscale.py``）重新認倍率。

    ``found`` 是在縮成原生大小的畫面上找到的；縮小時一像素粗的字樣筆畫會被縮壞，1.5 倍、2 倍常常分不出來。
    這裡回到原尺寸的畫面 ``source``，在那個位置附近找出圖示真正的取樣起點、取樣回原生大小再認一次。
    在原尺寸的畫面上對不到圖示時回傳 None。位置仍是 ``found`` 的（原生座標）。
    """
    locked = uiscale.lock(source, scale, (found.left * scale, found.top * scale), ICON_H, ICON_W, _body_score,
                          edge=int(np.ceil(EDGE_PAD * scale)))
    if locked is None or locked[2] < MATCH_MIN_SCORE:
        return None
    pixels = uiscale.sample(source, scale, np.arange(ICON_H), np.arange(ICON_W), locked[1], locked[0],
                            int(np.ceil(EDGE_PAD * scale)))
    return _read_labels(to_luma(pixels.astype(np.uint8)), found.left, found.top, round(locked[2], 3))
