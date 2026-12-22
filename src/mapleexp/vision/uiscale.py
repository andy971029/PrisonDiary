"""遊戲介面（UI）被放大成非整數倍時，直接在原尺寸的畫面上辨識。

回報 #48PANG／#UFC633：遊戲解析度選 3840x2160、分享出來的畫面是 2560x1440，狀態列、
小地圖這些介面被放大 1.25 倍，背景場景卻沒有。跟 ``scaling.py`` 處理的情況（整張 1366x768
的畫面被拉大）不一樣的地方在於：**每個字是各自放大的**。逐字比對原生字形，每個原生欄（列）
在畫面上出現 1 次或 2 次，但哪幾欄重複、每個字都不同（「2」甚至是 5 欄變 7 欄、兩個重複欄
只差 3 欄），找不到任何一套全畫面共用的取樣方式。整張縮回原大小，一定有幾個字被縮壞，
連找欄位用的「%」都認不出來。

所以這裡不縮畫面，改成把字形放大來比：

* ``measure``：倍率用量的。狀態列上緣那條長的亮線，原生長度固定是 ``BAR_LINE_NATIVE``
  （1366 寬的狀態列扣掉兩端邊框），量它在畫面上多長、相除就是倍率。不用猜解析度清單，
  解析度、Windows 縮放、視窗大小怎麼組合都一樣。
* ``expand``：把一張原生字形展開成「每一欄、每一列各畫 ⌊s⌋ 或 ⌈s⌉ 次」的所有版本，
  畫面上的字一定是其中之一。
* ``ScaledTemplates``：跟 ``TemplateSet`` 同樣的介面（``masks_for``、``median_width``、
  ``match``），外加 ``scale``。``locate``／``reader`` 照 ``scale`` 放大它們寫死的像素量，
  其他程式完全不用改。
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

import numpy as np

from .segment import normalize_glyph
from .templates import MatchResult, TemplateSet

# 狀態列上緣最長那條平滑線段在原生畫面上的長度（像素）。實測：1366x768 放大 1.874 倍的畫面上
# 量到 2550（1361）、介面放大 1.25 倍的畫面上量到 1707（1366）：量到的是狀態列上緣不同的線，
# 差 0.4%，取中間。這點誤差不影響字形展開（只看 ⌊s⌋、⌈s⌉ 與字形的寬高）。
BAR_LINE_NATIVE = 1363.0
# 線段兩端離遊戲畫面左右邊至少這麼多像素。
EDGE_CLEARANCE = 2

# 只在畫面最下面這個比例的範圍找那條線（狀態列一定貼著遊戲畫面的底）。
BAR_SEARCH_RATIO = 0.25
# 相鄰兩個像素每個通道都差不到這麼多，才算同一條線上的平滑段（畫面經過視訊壓縮，不會完全一樣）。
BAR_SMOOTH = 12
# 比這暗的不算（黑邊整列都很平滑，但不是狀態列）。
BAR_MIN_BRIGHT = 40
# 量出來比這短就不是狀態列（原生 1361 的四成多一點）。
BAR_MIN_LENGTH = 600

# 狀態列的範圍從那條線往上多抓幾個原生像素（量到的線不一定是最上面那條）。
BAR_ABOVE = 12

# 倍率離 1 這麼近就當作沒放大（量的誤差大約一兩個像素）。
NATIVE_TOLERANCE = 0.03

# 放大後的字形比原生的糙（邊緣多一點少一點），比對門檻放寬到這裡；前兩名差距的要求不變。
SCALED_MIN_SCORE = 0.72

# 找錨點（「%」、「EXP」字樣）用的放大版本：均勻放大、取樣起點挪這幾種小數。
ANCHOR_PHASES = (0.0, 0.25, 0.5, 0.75)

# 同一張字形一直出現（經驗值每格大多沒變），比對結果記起來。
MATCH_CACHE_MAX = 4096


@dataclass(frozen=True)
class Bar:
    """狀態列上緣那條線：畫面上的範圍 [left, right)、第幾列，以及換算出來的倍率。"""

    left: int
    right: int
    y: int
    scale: float

    @property
    def native(self) -> bool:
        return abs(self.scale - 1.0) < NATIVE_TOLERANCE

    def region(self, height: int) -> tuple[int, int, int, int]:
        """狀態列的大概範圍：那條線往上一點、往下到畫面底。"""
        return (self.left, max(0, self.y - int(round(BAR_ABOVE * self.scale))), self.right, height)


def measure(bgra: np.ndarray) -> Bar | None:
    """量狀態列上緣那條線，算出介面的放大倍率；找不到（還沒進遊戲、被擋住）回傳 None。"""
    height, width = bgra.shape[:2]
    if height < 20 or width < BAR_MIN_LENGTH:
        return None
    top = int(height * (1.0 - BAR_SEARCH_RATIO))
    band = bgra[top:, :, :3].astype(np.int16)
    smooth = (np.abs(np.diff(band, axis=1)).max(axis=2) <= BAR_SMOOTH)
    smooth &= band[:, 1:].max(axis=2) > BAR_MIN_BRIGHT
    # 每一列「以這一格結尾的連續平滑段」有多長：上一個不平滑的位置用累積最大值找。
    index = np.arange(smooth.shape[1])
    breaks = np.maximum.accumulate(np.where(smooth, -1, index), axis=1)
    runs = np.where(smooth, index - breaks, 0)     # 以這一格結尾的連續平滑「間隔」數
    # 只看每一段的結尾，而且兩端都不能碰到遊戲畫面的左右邊：整列一樣顏色的天空、
    # 補上的底色會從邊到邊，狀態列兩端有邊框，不會碰到。
    ends = smooth & ~np.concatenate([smooth[:, 1:], np.zeros((smooth.shape[0], 1), dtype=bool)], axis=1)
    lit = np.nonzero((bgra[top:, :, :3].max(axis=2) > BAR_MIN_BRIGHT).any(axis=0))[0]
    if lit.size == 0:
        return None
    content_left, content_right = int(lit[0]), int(lit[-1]) + 1
    first_pixel = index - runs + 1                  # 這一段的第一個像素
    last_pixel = index + 1                          # 這一段的最後一個像素
    ends &= (first_pixel > content_left + EDGE_CLEARANCE) & (last_pixel < content_right - 1 - EDGE_CLEARANCE)
    runs = np.where(ends, runs, 0)
    best = np.unravel_index(int(np.argmax(runs)), runs.shape)
    length = int(runs[best]) + 1                    # 間隔數 + 1 = 像素數
    if length < BAR_MIN_LENGTH:
        return None
    right = int(best[1]) + 2
    return Bar(left=right - length, right=right, y=top + int(best[0]), scale=length / BAR_LINE_NATIVE)


# ---------------------------------------------------------------- 字形展開


def _copies(n: int, scale: float, target: int) -> list[list[int]]:
    """n 個原生像素各畫 ⌊s⌋ 或 ⌈s⌉ 次、總共 target 個的所有分配方式。"""
    low = int(np.floor(scale))
    extra = target - n * low
    if low < 1 or extra < 0 or extra > n:
        return []
    out = []
    for chosen in itertools.combinations(range(n), extra):
        counts = [low] * n
        for i in chosen:
            counts[i] += 1
        out.append(counts)
    return out


def _sizes(n: int, scale: float) -> list[int]:
    return sorted({max(n, int(np.floor(n * scale))), max(n, int(np.ceil(n * scale)))})


def expand(mask: np.ndarray, scale: float) -> list[np.ndarray]:
    """原生字形放大 ``scale`` 倍後可能長成的所有樣子（每欄、每列各畫 ⌊s⌋ 或 ⌈s⌉ 次）。"""
    mask = np.asarray(mask, dtype=bool)
    height, width = mask.shape
    out = []
    for target_h in _sizes(height, scale):
        for rows in _copies(height, scale, target_h):
            tall = mask[np.repeat(np.arange(height), rows)]
            for target_w in _sizes(width, scale):
                for cols in _copies(width, scale, target_w):
                    out.append(tall[:, np.repeat(np.arange(width), cols)])
    return out


def upscale(mask: np.ndarray, scale: float, phase_x: float = 0.0, phase_y: float = 0.0) -> np.ndarray:
    """均勻放大（最近鄰），取樣起點挪 ``phase`` 個畫面像素。找錨點用，不必跟畫面上的一模一樣。"""
    mask = np.asarray(mask)
    height, width = mask.shape[:2]
    out_h, out_w = max(1, int(round(height * scale))), max(1, int(round(width * scale)))
    ys = np.minimum(height - 1, np.floor((np.arange(out_h) + phase_y) / scale).astype(np.int64))
    xs = np.minimum(width - 1, np.floor((np.arange(out_w) + phase_x) / scale).astype(np.int64))
    return mask[ys][:, xs]


def anchor_variants(mask: np.ndarray, scale: float) -> list[np.ndarray]:
    """找錨點用的幾個放大版本（不重複）。"""
    out: list[np.ndarray] = []
    for px in ANCHOR_PHASES:
        for py in ANCHOR_PHASES:
            candidate = upscale(mask, scale, px, py)
            if not any(c.shape == candidate.shape and np.array_equal(c, candidate) for c in out):
                out.append(candidate)
    return out


class ScaledTemplates:
    """把一組原生字形放大 ``scale`` 倍來比；介面跟 ``TemplateSet`` 的唯讀部分一樣。"""

    def __init__(self, base: TemplateSet, scale: float,
                 region: tuple[int, int, int, int] | None = None) -> None:
        self.base = base
        self.scale = float(scale)
        # 狀態列在畫面上的範圍 (left, top, right, bottom)：``locate`` 沒給 ``near`` 時只在這裡面找。
        self.region = region
        groups: dict[tuple[int, int], tuple[list[int], list[np.ndarray]]] = {}
        self._chars: list[str] = []
        self._anchors: dict[str, list[np.ndarray]] = {}
        for template in base._templates:
            if template.char not in self._chars:
                self._chars.append(template.char)
            code = self._chars.index(template.char)
            for variant in expand(template.mask, self.scale):
                codes, masks = groups.setdefault(variant.shape, ([], []))
                codes.append(code)
                masks.append(variant)
            self._anchors.setdefault(template.char, []).extend(anchor_variants(template.mask, self.scale))
        self._groups = {
            shape: (np.array(codes, dtype=np.int32), np.array(masks, dtype=bool))
            for shape, (codes, masks) in groups.items()
        }
        self._cache: dict[tuple, tuple[str, float, float, str]] = {}

    # ---------------------------------------------------------------- 跟 TemplateSet 一樣的介面

    def masks_for(self, char: str) -> list[np.ndarray]:
        return list(self._anchors.get(char, []))

    def median_width(self, chars: str = "0123456789") -> float | None:
        width = self.base.median_width(chars)
        return width * self.scale if width else width

    def __len__(self) -> int:
        return len(self.base)

    def match(self, mask: np.ndarray, min_score: float = 0.80, min_margin: float = 0.02) -> MatchResult:
        candidate = normalize_glyph(np.asarray(mask, dtype=bool))
        if candidate.size == 0 or not self._groups:
            return MatchResult(char="", score=0.0, margin=0.0)
        best = self._scores(candidate)
        if not best.any():
            return MatchResult(char="", score=0.0, margin=0.0)
        order = np.argsort(-best)
        top, second = int(order[0]), int(order[1]) if best.size > 1 else -1
        top_score = float(best[top])
        second_score = float(best[second]) if second >= 0 else 0.0
        runner_up = self._chars[second] if second >= 0 and second_score > 0 else ""
        margin = top_score - second_score
        if top_score < min(min_score, SCALED_MIN_SCORE) or margin < min_margin:
            return MatchResult(char="", score=top_score, margin=margin, runner_up=runner_up)
        return MatchResult(char=self._chars[top], score=top_score, margin=margin, runner_up=runner_up)

    # ---------------------------------------------------------------- 內部

    def _scores(self, candidate: np.ndarray) -> np.ndarray:
        """每個字元的最高 IoU。候選字跟展開版本可以差一欄一列（雜點、描邊），對齊方式都試。"""
        key = (candidate.shape, np.packbits(candidate).tobytes())
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        best = np.zeros(len(self._chars))
        height, width = candidate.shape
        for dh in (0, -1, 1):
            for dw in (0, -1, 1):
                group = self._groups.get((height + dh, width + dw))
                if group is None:
                    continue
                codes, masks = group
                canvas_h, canvas_w = max(height, height + dh), max(width, width + dw)
                for oy in range(abs(dh) + 1):
                    for ox in range(abs(dw) + 1):
                        cand = np.zeros((canvas_h, canvas_w), dtype=bool)
                        mine = np.zeros((len(masks), canvas_h, canvas_w), dtype=bool)
                        if dh >= 0 and dw >= 0:
                            cand[oy:oy + height, ox:ox + width] = candidate
                            mine[:, :height + dh, :width + dw] = masks
                        elif dh >= 0:
                            cand[oy:oy + height, :width] = candidate
                            mine[:, :height + dh, ox:ox + width + dw] = masks
                        elif dw >= 0:
                            cand[:height, ox:ox + width] = candidate
                            mine[:, oy:oy + height + dh, :width + dw] = masks
                        else:
                            cand[:height, :width] = candidate
                            mine[:, oy:oy + height + dh, ox:ox + width + dw] = masks
                        inter = (mine & cand).sum(axis=(1, 2))
                        union = (mine | cand).sum(axis=(1, 2))
                        scores = inter / np.maximum(union, 1)
                        np.maximum.at(best, codes, scores)
        if len(self._cache) >= MATCH_CACHE_MAX:
            self._cache.clear()
        self._cache[key] = best
        return best


# ---------------------------------------------------------------- 取樣回原生大小


# 起點每次挪這麼多試一遍（原尺寸的像素）。
PHASE_STEP = 0.25


def steps(reach: float, step: float = PHASE_STEP) -> list[float]:
    """-reach～reach，每 ``step`` 一個。"""
    count = int(round(reach / step))
    return [k * step for k in range(-count, count + 1)]


def sample(frame: np.ndarray, scale: float, rows: np.ndarray, cols: np.ndarray, top, left,
           edge: int = 0) -> np.ndarray | None:
    """原生第 r 列、第 c 欄取原尺寸畫面上第 ⌊top + r·scale⌋ 列、⌊left + c·scale⌋ 欄（BGR、浮點數）。

    ``rows``／``cols`` 是相對於起點的原生列、欄；``top``／``left`` 可以是純量，也可以是每一列×欄
    各自不同的陣列（各自放大的字，起點不一樣）。超出畫面回傳 None；``edge`` 是右緣外最多可以超出幾欄，
    超出的用最右邊那一欄補（貼著畫面右緣的圖示，畫面剛好切在那裡會少一兩欄）。
    """
    height, width = frame.shape[:2]
    ys = np.floor(np.asarray(top, dtype=np.float64) + np.asarray(rows)[:, None] * scale).astype(np.int64)
    xs = np.floor(np.asarray(left, dtype=np.float64) + np.asarray(cols)[None, :] * scale).astype(np.int64)
    ys, xs = np.broadcast_arrays(ys, xs)
    if ys.min() < 0 or xs.min() < 0 or ys.max() >= height or xs.max() >= width + edge:
        return None
    return frame[ys, np.minimum(xs, width - 1), :3].astype(np.float64)


def lock(frame: np.ndarray, scale: float, approx: tuple[float, float], height: int, width: int,
         scorer, reach: float = 2.0, edge: int = 0) -> tuple[float, float, float] | None:
    """一塊整張放大的圖（圖示），在原尺寸畫面上的起點 (left, top, 分數)。

    ``approx`` 是大概的左上角（縮小的畫面上找到的位置乘上倍率）。前後各 ``reach`` 個像素內的每一種
    起點，都把 ``height`` x ``width`` 取樣回原生大小交給 ``scorer``（回傳分數，越大越像），取最像的：
    起點對了，取回來的就是原生的那張圖本身。
    """
    rows, cols = np.arange(height), np.arange(width)
    best = None

    def visit(left: float, top: float) -> None:
        nonlocal best
        pixels = sample(frame, scale, rows, cols, top, left, edge)
        if pixels is None:
            return
        score = float(scorer(pixels))
        if best is None or score > best[2]:
            best = (left, top, score)

    # 先每半個像素試一次，再在最好的那個附近每四分之一個像素補試。
    for dy in steps(reach, 2 * PHASE_STEP):
        for dx in steps(reach, 2 * PHASE_STEP):
            visit(approx[0] + dx, approx[1] + dy)
    if best is None:
        return None
    left0, top0 = best[0], best[1]
    for dy in (-PHASE_STEP, 0.0, PHASE_STEP):
        for dx in (-PHASE_STEP, 0.0, PHASE_STEP):
            if dy or dx:
                visit(left0 + dx, top0 + dy)
    return best


class LayeredTemplates:
    """介面放大時，靠 OCR 自己學字形的讀取器（等級、楓幣）用的模板。

    先比這個倍率下學過的原尺寸字形（``own``，一般的 ``TemplateSet``），認不出來再比原生字形放大的版本
    （``base`` 展開成 :class:`ScaledTemplates`）。學新字形只學進 ``own``：原尺寸的字形不能混進原生的那一組。
    ``base`` 之後又學了新字形（數量變了）就重新展開。
    """

    def __init__(self, base: TemplateSet, scale: float) -> None:
        self.base = base
        self.scale = float(scale)
        self.own = TemplateSet()
        self._scaled: ScaledTemplates | None = None
        self._scaled_size = -1

    def _expanded(self) -> ScaledTemplates:
        if self._scaled is None or self._scaled_size != len(self.base):
            self._scaled = ScaledTemplates(self.base, self.scale)
            self._scaled_size = len(self.base)
        return self._scaled

    def match(self, mask: np.ndarray, min_score: float = 0.80, min_margin: float = 0.02) -> MatchResult:
        if len(self.own):
            found = self.own.match(mask, min_score=min_score, min_margin=min_margin)
            if found.char:
                return found
        return self._expanded().match(mask, min_score=min_score, min_margin=min_margin)

    # 學字形、回報學了什麼：都是 own 的。
    def add(self, char: str, mask: np.ndarray) -> bool:
        return self.own.add(char, mask)

    def added_since(self, count: int):
        return self.own.added_since(count)

    def chars(self) -> list[str]:
        return sorted(set(self.own.chars()) | set(self.base.chars()))

    def __len__(self) -> int:
        return len(self.own)

    def __bool__(self) -> bool:
        # 還沒學任何字形時長度是 0，但它不是「沒有模板」（``LevelReader`` 用 ``templates or TemplateSet()``）。
        return True


def inner_rect(rect: tuple[int, int, int, int], scale: float, width: int, height: int) -> tuple[int, int, int, int]:
    """縮小的畫面上的框 → 原尺寸畫面上的框。往內取整，免得把框外（框線、別的顏色）切進來。"""
    left, top, right, bottom = rect
    return (max(0, int(np.ceil(left * scale))), max(0, int(np.ceil(top * scale))),
            min(width, int(np.floor(right * scale))), min(height, int(np.floor(bottom * scale))))
