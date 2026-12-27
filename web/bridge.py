"""瀏覽器版的膠水層：JS 把畫面餵進來，這裡用桌面版同一套辨識與追蹤邏輯算。

整個檔案在 Pyodide 裡執行。刻意不碰 ``core/session.py``：那一層綁了地圖面板、
SQLite 與 Windows 視窗管理。經驗值（模板比對）已經在真實畫面上驗證過，現在加上
等級、職業、角色名、地圖，以及背包裡的楓幣（``vision/meso.py``、``core/meso.py``）。

身分辨識的 OCR 在 JS 端（Tesseract.js），而 Python 這邊的 tick 是同步的。兩邊的
銜接是「掛號制」：Python 把要辨識的圖前處理好、以 PNG data URL 放進 payload 的
``ocr`` 欄位，JS 非同步辨識完再呼叫 ``ocr_result()`` 交回文字。辨識期間 tick 照常
跑，不會卡住經驗值的取樣。

跟桌面版的對應：

* ``FrameCapturer`` 取代 ``win32.capture.WindowCapturer``。介面跟 ``tests/test_autosetup.py``
  裡的假擷取器一樣，所以 ``StatusReader`` 與 ``auto_configure`` 完全不用改。
* ``WebSession.tick()`` 是 ``TrackingSession.tick()`` 的縮水版：只有 reader → tracker。
  驅動者是 JS 的 ``setInterval``，跟桌面版「浮窗用 Tk after、主控台用 while」是
  同一個想法 —— tick 不自己開迴圈。
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import time
import unicodedata
from collections import Counter

import numpy as np

from mapleexp.autosetup import auto_configure, builtin_templates_path
from mapleexp.config import Config, Roi, TrackerConfig
from mapleexp.gamedata import MapRecord, MapVocabulary
from mapleexp.core import jobvocab, mapvocab
from mapleexp.core.meso import MesoTracker
from mapleexp.core.expcoupon import CouponWatch
from mapleexp.core.prayer import PrayerWatch
from mapleexp.core.stats import format_elapsed, format_exp, format_rate
from mapleexp.core.tracker import ACTIVE, IDLE, PAUSED, WARMUP, Tracker
from mapleexp.vision import identity as ident
from mapleexp.vision import meso as mesovision
from mapleexp.vision import expcoupon as couponvision
from mapleexp.vision import prayer as prayervision
from mapleexp.vision import ocr, panels, pngio
from mapleexp.vision import scaling, uiscale
from mapleexp.core.reading import StatusReading
from mapleexp.vision.locate import closing_bracket_columns, locate_exp_field
from mapleexp.vision.reader import StatusReader
from mapleexp.vision.templates import TemplateSet, pack
from mapleexp.win32.capture import CaptureError, Frame

STATE_LABELS = {
    WARMUP: "等待第一筆經驗",
    ACTIVE: "追蹤中",
    IDLE: "閒置中",
    PAUSED: "無法讀取",
}

# 連續讀不到幾格才懷疑 ROI 偏了（視窗被縮放）並重新定位；兩次重新定位至少隔幾秒。
RELOCATE_AFTER_MISSES = 5
RELOCATE_INTERVAL_SEC = 10.0
WIDEN_CHECK_SEC = 10.0
# 經驗值欄位找不到時，多久猜一次「遊戲是不是把小畫面放大顯示」（2560 寬的視窗實測是
# 1366x768 放大 1.874 倍）。要把整張畫面縮幾次再找，瀏覽器裡要一秒上下，不能每格都做。
VIEW_PROBE_SEC = 5.0

# 速率與「最近累計」用同一個時間窗。注意它是**活躍時間**窗（閒置時鐘會停），
# 所以掛機或發呆的那幾分鐘不會把速率拉低；整場平均也是除以活躍時間，跟桌面版一致。
RATE_WINDOW_SEC = 600


# 角色名與職業多久重新確認一次（跟桌面版 CHARACTER_RECHECK_SEC 同一個理由：
# 只有那塊像素真的變了才重辨識）。
CHARACTER_RECHECK_SEC = 5.0
# 中文兩行各用這幾個倍率辨識、取字數最多的（桌面版 recognize_best 同一招）。
CHARACTER_OCR_SCALES = (3, 4, 6)
# 換角色一定會經過選角畫面，經驗值欄位會消失好幾格（tracker 進入 PAUSED）。欄位回來
# 時先不餵 tracker，馬上重讀角色名，確認是不是同一隻再接著算；最多等這麼久，OCR 沒回來
# 就照常接續。不等的話，新角色的經驗會在名字讀出來之前就被當成舊角色的增量或死亡。
CHARACTER_VERIFY_SEC = 6.0
# 兩次讀到的名字相似度低於這個值才算換角色。同一隻角色換倍率重讀，偶爾會錯一個字，
# 不能因為這樣就把統計歸零。
CHARACTER_SAME_RATIO = 0.5
# 名牌重讀出一個不像的名字，經驗值欄位卻沒消失過（沒經過選角畫面）：多半是名牌被特效、聊天框、
# 別的玩家蓋到讀錯了，不當作換角色。同一個新名字連續讀到這麼多次才信（萬一真的換了卻沒看到欄位消失）。
CHARACTER_CONFIRM_READS = 3
# 使用者修正過的名牌：這次的名字墨跡跟存下來的比，不一樣的像素不超過墨跡的這個比例就算同一塊名牌。
# 串流壓縮會讓字的邊緣差一兩個像素，同一個名字實測遠低於這個數；不同名字（哪怕只差一個字）遠高於它。
NAME_FIX_TOLERANCE = 0.12
NAME_FIX_MAX = 20
# 等級方塊只有 22x13，要多個倍率互相印證。實測 Tesseract 的英文模型在 3/4/6/8 倍
# 都讀出 45，沒有分歧；中文模型讀同一塊則 4 個倍率只有 2 個有回答，所以數字走英文模型。
LEVEL_OCR_SCALES = (3, 4, 6, 8)
# 小地圖面板要靠標題列「小地圖」三個字認（桌面版 PanelTracker 同一招），OCR 是
# 非同步的，所以搜尋失敗後隔幾秒再試；搜尋範圍沿用桌面版（畫面左上角的比例）。
MINIMAP_TITLE = "小地圖"
MINIMAP_SEARCH_INTERVAL_SEC = 5.0
MINIMAP_TITLE_SCALES = (3, 4, 5)
MINIMAP_MAX_BARS = 6
# 面板還記著、卻連續這麼多格讀不到地圖名區，才當作面板被搬走或收合而重找。
MAP_LOST_TICKS = 5
MAP_NAME_RETRY_SEC = 5.0
MAP_OCR_SCALES = (3, 4, 6)
# 換地圖只能走傳送點、或回村（回村卷軸、死亡都回到這張圖的 returnMap）。小地圖讀到的新地圖
# 離原本的圖超過這麼多個傳送點、也不是原本那張圖的回村地圖，多半是讀錯：先當作還在原地，
# 新地圖連續看到 MAP_CONFIRM_SEC 秒才信（搭船、計程車、指定村莊的回城卷軸）。換角色時不檢查。
MAP_NEAR_HOPS = 2
MAP_CONFIRM_SEC = 60.0
# 同一組字形辨識失敗幾次就放棄（字形變了會重新計算）。
OCR_RETRY_LIMIT = 3
LEVEL_SLOW_RETRY_SEC = 10.0
# 楓幣：背包沒開時隔幾秒整張畫面找一次楓幣框（一次約 30ms，不要每格都找）；
# 記住的位置連續幾格不是白框了，就當背包被關掉或拖走，重新找。
MESO_SEARCH_INTERVAL_SEC = 3.0
MESO_LOST_TICKS = 2
# 楓幣框裡的數字是黑字白底，跟等級一樣走數字模型、多倍率互相印證。
MESO_OCR_SCALES = (3, 4, 6, 8)
# 最上面那一排找不到祈禱圖示時（視窗模式，buff 在遊戲視窗頂端而不是畫面頂端），
# 多久到畫面上半部大範圍找一次。大範圍找很慢（瀏覽器裡約 0.3 秒，整頁會頓一下），不能每格都做；
# 找到之後就跟著位置走，圖示不見再出現時也先看原來那一列。
# 連續這麼多次都沒找到（多半是身上根本沒有祈禱），間隔就每次加倍，最長到上限。
PRAYER_WIDE_SEARCH_SEC = 5.0
PRAYER_WIDE_QUICK_TRIES = 3
PRAYER_WIDE_SEARCH_MAX_SEC = 30.0
# 經驗加倍券：沒看到圖示時隔這麼久才在 buff 那一排重找一次（找到之後每格只看原位置附近，很便宜）。
COUPON_SEARCH_SEC = 2.0


def _png_data_url(gray: np.ndarray) -> str:
    return "data:image/png;base64," + base64.b64encode(pngio.encode_png(gray)).decode("ascii")


class FrameCapturer:
    """桌面版 ``WindowCapturer`` 的替身：畫面由 JS 餵進來，這裡只負責切 ROI。"""

    def __init__(self) -> None:
        self.frame: np.ndarray | None = None

    def set_frame(self, rgba, width: int, height: int) -> None:
        """收下 canvas 的 ``getImageData`` 結果。

        canvas 給的是 RGBA，桌面版擷取層給的是 BGRA（Windows DIB 的順序），整條
        辨識管線都照 BGRA 寫 —— 這裡換通道，下游就一行都不用改。
        """
        if not isinstance(rgba, (bytes, bytearray, memoryview)):
            rgba = rgba.to_bytes()      # Pyodide 的 JsProxy（Uint8ClampedArray）
        pixels = np.frombuffer(rgba, dtype=np.uint8).reshape(int(height), int(width), 4)
        self.frame = pixels[..., [2, 1, 0, 3]]

    def capture_client(self) -> Frame:
        if self.frame is None:
            raise CaptureError("尚未收到畫面")
        return Frame(pixels=self.frame, backend="browser")

    def capture_roi(self, roi: Roi) -> Frame:
        frame = self.capture_client()
        height, width = frame.pixels.shape[:2]
        left, top, right, bottom = roi.to_pixels(width, height)
        return Frame(pixels=frame.pixels[top:bottom, left:right], backend="browser")

    def close(self) -> None:
        self.frame = None


EMPTY_ROIS: dict[str, tuple[int, int, int, int] | None] = {
    "level": None, "job": None, "name": None, "map": None,
}


class WebSession:
    """一場追蹤。JS 每隔設定的秒數（預設 1 秒）呼叫一次 ``tick()``，拿回 JSON 字串畫到頁面上。"""

    def __init__(self, templates: TemplateSet | None = None, require_bracket: bool = True) -> None:
        # 綠色的 ``]`` 看不到就代表欄位被擋住，這一格不計。合成畫面沒有綠色括號，
        # 單元測試用 False 跳過；真的遊戲畫面一律要開。
        self.require_bracket = require_bracket
        self.occluded = False
        # 不讀磁碟上的設定檔：瀏覽器裡沒有 %LOCALAPPDATA%，而且 ROI 每次分享視窗
        # 都重新找，便宜（不到 0.2 秒）又不會沿用到錯的。
        self.cfg = Config()
        self.cfg.tracker.rate_windows = [RATE_WINDOW_SEC]
        self.cfg.tracker.eta_window = RATE_WINDOW_SEC
        self.templates = templates or TemplateSet.load(builtin_templates_path())
        self.capturer = FrameCapturer()
        self.reader: StatusReader | None = None
        self.tracker = Tracker(self.cfg.tracker)
        self.message = "尚未開始"
        self.rect: tuple[int, int, int, int] | None = None
        self._relocated_at = 0.0
        self._widen_checked_at = 0.0
        # 遊戲被放大顯示時，原始畫面上要縮回原大小的那個框；頁面照它縮好畫面再送進來。
        self.view: scaling.View | None = None
        self._view_probed_at = -VIEW_PROBE_SEC
        # 只有介面（狀態列、小地圖…）各自放大、縮不回去的時候（``vision/uiscale.py``）：頁面照送原始畫面，
        # 經驗值用放大的字形在原尺寸上比；其他讀取（楓幣、祈禱、等級…）在這裡縮成原大小的畫面上讀，
        # 它們記下的位置都是縮小後的座標，交給頁面前再換回原始畫面的座標。
        self.ui: uiscale.ScaledTemplates | None = None
        self._ui_cache: dict[float, uiscale.ScaledTemplates] = {}
        self._native: np.ndarray | None = None

        # 身分：等級、職業、角色名
        self.level_reader = ident.LevelReader()
        self.level: int | None = None
        self.job = ""
        self.character = ""
        self._level_misses: dict[str, int] = {}
        self._level_last_try = 0.0
        self.boost = 1.0
        self.level_status = ""
        self._character_key = ""
        self._character_checked_at = -CHARACTER_RECHECK_SEC
        self._verify_until: float | None = None
        self._pause_verified = False
        # 使用者修正過的名字：[(名字那一行的墨跡, 正確的名字)]，名牌長得一樣就直接用，不靠 OCR
        self._name_fixes: list[tuple[np.ndarray, str]] = []
        self._name_mask: np.ndarray | None = None      # 最近一次讀的名字那一行的墨跡
        # 名牌讀到跟現在不像的名字、但沒經過選角畫面：記著它連續讀到幾次
        self._rival_name = ""
        self._rival_reads = 0
        # 每隻角色以前讀到的最高等級（頁面從歷史紀錄算好交進來）：等級不會降，比它低的答案都是讀錯
        self._level_floors: dict[str, int] = {}
        self._notices: list[str] = []
        self._ocr_outbox: list[dict] = []
        # 靠 OCR 新學會的字形（楓幣、等級），頁面收去回報後端：收集各台電腦學到的長相，之後整理進內建字形。
        self._learned: list[dict] = []
        self._ocr_inflight: dict[str, dict] = {}
        self._ocr_ready = False
        # 每一項資料「從畫面哪一塊讀來的」，頁面拿去裁放大圖，讓人肉眼核對辨識有沒有看對。
        self._rois: dict[str, tuple[int, int, int, int] | None] = dict(EMPTY_ROIS)
        self._rois_size: tuple[int, int] | None = None

        # 地圖：先找到小地圖面板，再從面板內容區定位名稱區；指紋連續穩定才算換圖。
        self.map_watcher = ident.MapWatcher()
        # map_id／map_name 是確認過的地圖（統計、頁面都用它）；_seen_map_id 是小地圖這一格的指紋，
        # 名字讀出來、跟原本的圖接得上（_settle_map）才換過去。
        self.map_id = ""
        self.map_name = ""
        self._seen_map_id = ""
        self._map_candidate = ""
        self._map_candidate_since = 0.0
        self._map_free = False          # 剛換角色：下一張圖不檢查遠近
        self._map_near: dict[str, set[str]] = {}
        self._map_names: dict[str, str] = {}
        self._map_scores: dict[str, float] = {}
        self.map_vocab = MapVocabulary()
        self._minimap_body: tuple[int, int, int, int] | None = None
        self._minimap_searched_at = -MINIMAP_SEARCH_INTERVAL_SEC
        # 給畫面顯示「為什麼還沒找到小地圖」：卡在哪一步一眼就看得出來。
        self.map_status = "等待文字辨識引擎"
        self._map_misses = 0
        self._map_name_checked_at = -MAP_NAME_RETRY_SEC
        self._map_checked_id = ""
        # 上一次拿到經驗是在哪張圖。在別張圖拿到經驗就整個重算（例如回村莊交任務的大筆經驗，
        # 不該混進接下來打怪的速率）；只看「拿到經驗的地方」，路過的圖不算。
        # 比的是辨識出來的地圖名稱：像素指紋對同一張圖不穩（框框偏 1px、半透明底下的場景
        # 都會換一個指紋），拿它比會動不動就重算。指紋只用來認出「名字是同一張圖重讀的」。
        self._gain_map_id = ""
        self._gain_map_name = ""
        # tracker 每重算一次就 +1，頁面看到它變了就知道累計值是從零重新起算的。
        self.epoch = 0

        # 楓幣：要開著背包才讀得到。跟經驗值各算各的，換地圖不重算（錢在哪裡賺都是錢）。
        self.meso = MesoTracker(window_sec=RATE_WINDOW_SEC)
        self.meso_reader = mesovision.MesoReader()
        # 介面放大時用的楓幣、等級讀取器（每個倍率一組，見 ``uiscale.LayeredTemplates``）。
        self._meso_scaled: dict[float, mesovision.MesoReader] = {}
        self._level_scaled: dict[float, ident.LevelReader] = {}
        self._meso_rect: tuple[int, int, int, int] | None = None
        self._meso_searched_at = -MESO_SEARCH_INTERVAL_SEC
        self._meso_misses = 0
        self._meso_ocr_misses: dict[str, int] = {}
        self._meso_last_try = 0.0
        self._meso_raw = ""

        # 神聖祈禱：開著辨識才會找畫面右上角的 buff 圖示。
        self.prayer = PrayerWatch()
        self._prayer_icon: tuple[int, int] | None = None    # 這一格圖示的左上角，沒找到是 None
        self._prayer_row: int | None = None                 # 上次找到圖示的那一列；不見再出現時先看這裡
        self._prayer_size: tuple[int, int] | None = None    # 記下那一列時的畫面大小，變了就作廢
        self._prayer_wide_at = float("-inf")
        self._prayer_wide_misses = 0                        # 大範圍搜尋連續幾次沒找到
        self._prayer_read: dict | None = None     # 這一格實際讀到什麼（匯出樣本用），沒找到圖示是 None
        # 介面放大時：圖示在原尺寸畫面上的取樣起點（對應哪個縮小後的位置），和上一格數字用的起點。
        self._prayer_lock: tuple | None = None
        self._prayer_phases: tuple | None = None
        self._frame_at: float | None = None       # 收到這一格畫面的時間：倒數要照截圖當下算，不是照處理完的時間

        # 經驗加倍券：一直都在找（不用開關），只回答現在幾倍、持續多久；用了多久由頁面照活躍時間累計。
        self.coupon = CouponWatch()
        self._coupon_icon: tuple[int, int] | None = None
        self._coupon_searched_at = float("-inf")
        self._coupon_read: dict | None = None

    # ------------------------------------------------------------------ #

    def feed_frame(self, rgba, width: int, height: int) -> None:
        self._frame_at = time.monotonic()
        self.capturer.set_frame(rgba, width, height)
        self._native = None

    # ---------------------------------------------------------------- 介面放大

    @property
    def exp_templates(self):
        """讀經驗值用的字形：介面放大時是放大過的那一組。"""
        return self.ui if self.ui is not None else self.templates

    @property
    def ui_scale(self) -> float:
        return self.ui.scale if self.ui is not None else 1.0

    def _frame(self) -> np.ndarray | None:
        """經驗值以外的讀取用的畫面：介面放大時縮成原大小（每格算一次），其他時候就是收到的那張。"""
        frame = self.capturer.frame
        if self.ui is None or frame is None:
            return frame
        if self._native is None:
            height, width = frame.shape[:2]
            scale = self.ui.scale
            view = scaling.View(x=0.0, y=0.0, w=float(width), h=float(height),
                                width=max(1, int(round(width / scale))), height=max(1, int(round(height / scale))))
            self._native = np.ascontiguousarray(scaling.resample(frame, view))
        return self._native

    def _to_native(self, rect):
        """原始畫面的座標 → 縮小後的畫面座標。"""
        if rect is None or self.ui is None:
            return rect
        k = self.ui.scale
        return tuple(int(round(v / k)) for v in rect)

    def _to_source(self, rect):
        """縮小後的畫面座標 → 原始畫面（頁面拿來裁放大圖的那張）的座標。"""
        if rect is None:
            return None
        if self.ui is None:
            return list(rect)
        k = self.ui.scale
        return [int(round(v * k)) for v in rect]

    def set_boost(self, factor: float) -> None:
        """經驗加倍券試算：只放大「收益」類的顯示數字，剩餘經驗與存檔用的原始累計不動。"""
        self.boost = max(1.0, float(factor))

    def set_timing(self, interval_sec: float, idle_sec: float) -> None:
        """頁面設定：幾秒取樣一次、經驗停多久算閒置（0 = 不判定閒置）。馬上生效，不用重算。

        tracker 每次都直接讀設定物件，改了下一格就照新門檻算；已經累計的活躍／閒置不回頭改。
        取樣間隔本身由 JS 的 setInterval 控制，這裡只記著，讓 tracker 的設定跟實際一致。

        「短暫遮蔽照算」的上限要跟著間隔放大：10 秒一格時漏讀兩格，兩筆讀數就差 30 秒，
        用預設的 30 秒會被當成長中斷整段捨棄。至少容得下 ``miss_to_pause`` 格漏讀。
        """
        interval = max(0.1, float(interval_sec))
        self.cfg.tracker.sample_interval = interval
        self.cfg.tracker.max_bridge_sec = max(
            TrackerConfig.max_bridge_sec, interval * (self.cfg.tracker.miss_to_pause + 1)
        )
        self.cfg.tracker.idle_pause_sec = max(0.0, float(idle_sec))
        self.meso.bridge_sec = self.cfg.tracker.max_bridge_sec

    def set_prayer(self, on: bool) -> None:
        """開始／停止追蹤神聖祈禱圖示。停止再開會從頭找。"""
        self.prayer.set_enabled(on)
        self._prayer_icon = None
        self._prayer_row = None
        self._prayer_wide_at = float("-inf")
        self._prayer_wide_misses = 0

    def set_ocr_ready(self, ready: bool) -> None:
        """JS 端的 OCR 引擎載好了才開始掛號；沒載好就掛的號沒人處理，只會卡在待辦裡。"""
        self._ocr_ready = bool(ready)

    def set_name_fixes(self, fixes_json: str) -> int:
        """載入使用者修正過的名字（``[{w, h, bits, name}]``，見 :func:`pack_mask`），回傳幾筆。

        現在畫面上的名牌就是其中一筆的話，馬上改用那個名字（同一隻角色改名，不重算統計）。
        """
        fixes = []
        for item in json.loads(fixes_json or "[]")[-NAME_FIX_MAX:]:
            mask = unpack_mask(item)
            name = clean_name(str(item.get("name") or "")) if isinstance(item, dict) else ""
            if mask is not None and name:
                fixes.append((mask, name))
        self._name_fixes = fixes
        fixed = self._fixed_name(self._name_mask)
        if fixed and self.character:
            self.character = fixed
        return len(fixes)

    def name_signature(self) -> str:
        """目前名牌上名字那一行的墨跡（JSON），頁面存成修正用；還沒讀過名字是 ``null``。"""
        return json.dumps(pack_mask(self._name_mask) if self._name_mask is not None else None)

    def _fixed_name(self, mask: np.ndarray | None) -> str:
        if mask is None:
            return ""
        for known, name in reversed(self._name_fixes):
            if masks_match(mask, known):
                return name
        return ""

    def set_map_vocab(self, rows_json: str) -> int:
        """載入網頁附的地圖清單快照（``[[id, street, name], ...]``），回傳筆數。"""
        rows = json.loads(rows_json)
        self.map_vocab = MapVocabulary(
            tuple(MapRecord(str(i), str(street), str(name)) for i, street, name in rows),
            source="快照",
        )
        return len(self.map_vocab)

    def set_map_links(self, mapbook_json: str) -> int:
        """載入 mapbook.json（傳送點 ``to``、回村地圖 ``ret``），算出每張圖附近的地圖，回傳張數。"""
        maps = json.loads(mapbook_json).get("maps", [])
        names = {m["id"]: f"{m.get('street', '')} {m.get('name', '')}".strip() for m in maps if "id" in m}
        links: dict[str, set[str]] = {}
        back: dict[str, set[str]] = {}
        for m in maps:
            me = names.get(m.get("id"))
            if not me:
                continue
            links.setdefault(me, set())
            for target in m.get("to") or []:
                if target in names:
                    # 傳送點有時只有單向資料，兩邊都算
                    links[me].add(names[target])
                    links.setdefault(names[target], set()).add(me)
            if m.get("ret") in names:
                back.setdefault(me, set()).add(names[m["ret"]])
        near = {}
        for name in links:
            reach = {name}
            edge = {name}
            for _ in range(MAP_NEAR_HOPS):
                edge = set().union(*(links.get(n, set()) for n in edge)) - reach
                reach |= edge
            near[name] = reach | back.get(name, set())
        # 炎魔前置第一階段（阿杜比斯的任務Ⅰ）：內部有多個腳本傳送點與會傳回外區的陷阱寶箱，
        # 同階段全部 30 張圖互相可達，外區與「通往殘暴炎魔之門」也相連，避免換區被 60 秒鎖住。
        zakum_names = {n for n in names.values() if n.startswith("阿杜比斯的任務Ⅰ ")}
        gate_name = next((n for n in names.values() if n.endswith(" 通往殘暴炎魔之門")), "")
        if zakum_names:
            for zname in zakum_names:
                near.setdefault(zname, set()).update(zakum_names)
                if gate_name:
                    near[zname].add(gate_name)
            if gate_name:
                near.setdefault(gate_name, set()).update(zakum_names)
        self._map_near = near
        return len(near)

    def set_level_floors(self, floors_json: str) -> int:
        """每隻角色以前讀到的最高等級（``{名字: 等級}``），回傳幾隻。"""
        floors = {}
        for name, level in (json.loads(floors_json or "{}") or {}).items():
            if isinstance(level, int) and 1 <= level <= ident.MAX_LEVEL:
                floors[str(name)] = level
        self._level_floors = floors
        return len(floors)

    def _level_floor(self) -> int:
        """現在這隻角色的等級不可能低於多少：以前的紀錄、這次已經讀到的等級。"""
        floor = self._level_floors.get(self.character, 0) if self.character else 0
        return max(floor, self.level or 0)

    def resume(self) -> None:
        """暫停／重新分享後呼叫：下一筆讀數只當新基準，空窗期間的經驗與時間都不算。"""
        self.tracker.mark_discontinuity()
        self.meso.mark_discontinuity()

    def reset_identity(self) -> None:
        """結算後連角色／職業／等級／地圖一起清掉，下一格重新辨識（版面位置仍沿用）。"""
        self.level = None
        self.job = ""
        self.character = ""
        self._character_key = ""
        self._character_checked_at = -CHARACTER_RECHECK_SEC
        self._name_mask = None
        self._rival_name = ""
        self._rival_reads = 0
        self._verify_until = None
        self._pause_verified = False
        self._level_misses.clear()
        self.level_status = ""
        self._forget_minimap()
        self.map_watcher = ident.MapWatcher()
        self.map_id = self.map_name = ""
        self._seen_map_id = self._map_candidate = ""
        self._map_free = False
        self._map_scores.clear()

    def reset(self) -> None:
        """重新計算，但 ROI 留著（視窗沒動就不用重找）。"""
        self._restart_tracker()
        self.meso.reset()

    def _restart_tracker(self) -> None:
        self.tracker.reset()
        self._gain_map_id = self._gain_map_name = ""
        self.epoch += 1

    def tick(self) -> str:
        # 楓幣與祈禱都不靠經驗值欄位，先讀；經驗值欄位找不到時也照算。
        self._scan_meso()
        self._scan_prayer()
        self._scan_coupon()
        if self.reader is None:
            self._locate(force=True)
            if self.reader is None:
                self._maybe_probe_view()
            if self.reader is None:
                return self._payload(None)

        try:
            reading = self.reader.read()
        except CaptureError as exc:
            self.message = str(exc)
            return self._payload(None)

        reading = self._reject_if_occluded(reading)
        if reading.ok and self.tracker.state == PAUSED:
            self._begin_character_verify()
        if reading.ok and self._verifying():
            # 先不餵：等角色名確認完，下一筆讀數再跟中斷前的基準比（或換角色後重新起算）。
            self._scan_identity()
            snapshot = self.tracker.snapshot()
            self.message = "確認角色中…"
            return self._payload(snapshot, reading.raw_exp)
        self._feed_tracker(reading)
        snapshot = self.tracker.snapshot()
        if reading.ok:
            self._pause_verified = False
            self._scan_identity()
            self._maybe_widen_roi()

        if not reading.ok:
            self.message = reading.reason
            # 連續讀不到可能是視窗被縮放、ROI 偏了。跟桌面版 auto_configure 一樣：
            # 先試讀舊 ROI，讀不到才重新定位，定位也失敗就沿用舊的等它回來。
            # 被擋住時重新定位只會抓到殘缺的一截，等它露出來比較好。
            # 被擋住太久也重找一次（例如數字變長、``]`` 跑出 ROI 右邊），但只接受看得到
            # ``]`` 的結果：真的被擋住時找到的是殘缺的一截，不會拿來蓋掉好的 ROI。
            if snapshot.consecutive_misses >= RELOCATE_AFTER_MISSES:
                now = time.monotonic()
                if now - self._relocated_at >= RELOCATE_INTERVAL_SEC:
                    self._relocated_at = now
                    if self.occluded:
                        self._refit_roi(require_wider=False)
                    else:
                        self._locate(force=False)
        else:
            self.message = ""
        return self._payload(snapshot, reading.raw_exp)

    def _feed_tracker(self, reading: StatusReading) -> None:
        """餵 tracker；這筆經驗若是在跟上一筆不同的地圖拿到的，就從這筆重新算起。

        讓觸發的那筆經驗留在新的統計裡：從換圖前的最後一個基準重新起算，再餵這一筆。
        地圖名稱還沒讀出來（小地圖沒開、換圖中、OCR 還沒回來）時不判斷，也不更新紀錄。
        同一個指紋的名字被重讀改掉（OCR 這次讀得比較好）不算換圖。
        """
        base = self.tracker.baseline
        gains = self.tracker.snapshot().gain_events
        self.tracker.feed(reading)
        if self.tracker.snapshot().gain_events == gains or not self.map_id or not self.map_name:
            return
        if (
            self._gain_map_name
            and self._gain_map_name != self.map_name
            and self._gain_map_id != self.map_id
        ):
            self._restart_tracker()
            if base is not None:
                self.tracker.feed(base)
                self.tracker.feed(reading)
            self._notices.append(f"在{self.map_name}拿到經驗，跟上次不同地圖，統計重新計算。")
        self._gain_map_id = self.map_id
        self._gain_map_name = self.map_name

    # ------------------------------------------------------------------ #

    def _locate(self, force: bool) -> None:
        auto = auto_configure(
            self.cfg, self.capturer, self.exp_templates, force=force, template_source="內建模板"
        )
        self.message = auto.message
        if auto.located is not None:
            self.rect = auto.located.rect
        if auto.ok and self.reader is None:
            self.reader = StatusReader(self.capturer, self.cfg.reader, self.exp_templates)

    def source_changed(self) -> None:
        """分享的畫面大小變了（換視窗、視窗縮放）：之前猜的放大倍率作廢，下一格起送進來的是原始畫面。"""
        if self.view is not None or self.ui is not None:
            self.view = None
            self.ui = None
            self._native = None
            self._forget_positions()
        self._view_probed_at = -VIEW_PROBE_SEC

    def _maybe_probe_view(self) -> None:
        """原始畫面找不到經驗值欄位：看是不是遊戲畫面被放大了。

        先量狀態列算出放大倍率（``uiscale.measure``）。整張畫面一起放大（``scaling``）的話縮回去
        就讀得到，之後頁面照框縮好再送；縮回去還是讀不到，就是介面各自放大，改用放大的字形
        在原尺寸上讀（``uiscale``）。兩種都只試量出來的那個倍率，不用每種解析度都縮一次。
        """
        frame = self.capturer.frame
        now = time.monotonic()
        if self.view is not None or self.ui is not None or frame is None:
            return
        if now - self._view_probed_at < VIEW_PROBE_SEC:
            return
        self._view_probed_at = now
        bar = uiscale.measure(frame)
        if bar is not None and bar.scale < scaling.MIN_SCALE:
            return
        # 量不到狀態列（被擋住、版面不一樣）就照舊每種解析度都試；介面各自放大的情況一定要量得到倍率。
        view = scaling.find_view(frame, self.templates, scale=bar.scale if bar is not None else None)
        if view is not None:
            self.view = view
            self._forget_positions()
            self.capturer.frame = np.ascontiguousarray(scaling.resample(frame, view))
            self._locate(force=True)
            self._notices.append(f"遊戲畫面是 {view.width}x{view.height} 放大顯示的，改成縮回原大小辨識。")
            return
        if bar is None:
            return
        key = round(bar.scale, 3)
        if key not in self._ui_cache:
            self._ui_cache[key] = uiscale.ScaledTemplates(self.templates, bar.scale)
        ui = self._ui_cache[key]
        ui.region = bar.region(int(frame.shape[0]))
        self.ui = ui
        self._native = None
        self._forget_positions()
        self._locate(force=True)
        if self.reader is None:
            self.ui = None          # 放大的字形也讀不到：不是這個原因，等下次再量
            self._native = None
            self._forget_positions()
            return
        self._notices.append(f"遊戲介面放大了 {bar.scale:.2f} 倍，改用放大的字形在原尺寸畫面上辨識。")

    def _forget_positions(self) -> None:
        """畫面座標換了一套：記下的位置（經驗值、楓幣框、小地圖、祈禱圖示）都要重找。"""
        self.reader = None
        self.rect = None
        self.cfg.reader.exp_roi = Roi()
        self._meso_rect = None
        self._meso_searched_at = -MESO_SEARCH_INTERVAL_SEC
        self._forget_minimap()
        self._minimap_searched_at = -MINIMAP_SEARCH_INTERVAL_SEC
        self._prayer_size = None
        self._prayer_lock = self._prayer_phases = None
        self._coupon_icon = None
        self._coupon_searched_at = float("-inf")
        self._rois = dict(EMPTY_ROIS)

    def _reject_if_occluded(self, reading: StatusReading) -> StatusReading:
        """欄位右端的綠色 ``]`` 不見了：資料不齊全，寧可這格不算，也不要把讀到一半的數字記進去。"""
        self.occluded = False
        rect = self._current_rect()
        frame = self.capturer.frame
        if not self.require_bracket or not reading.ok or rect is None or frame is None:
            return reading
        # 整個欄位內都找：升級後經驗歸零、數字變短，``]`` 會離開 ROI 的右緣往左移，
        # 但資料是完整的。只看右緣的話每一格都會被當成被擋住，永遠卡在「無法讀取」。
        if closing_bracket_columns(frame, rect, left_reach=rect[2] - rect[0], scale=self.ui_scale):
            return reading
        self.occluded = True
        return StatusReading.failed(
            reading.mono, reading.wall,
            reason="經驗值欄位被擋住（看不到綠色的 ]），資料不完整，暫停計算",
            raw_exp=reading.raw_exp,
        )

    def _maybe_widen_roi(self) -> None:
        """欄位被滑鼠或特效遮住時重新定位，只會找到露出來的那一截，ROI 就此變窄、
        遮蔽移開後也不會自己長回來（實測 68 寬的欄位縮成 50，開頭數字被切掉）。
        所以讀得到時也定期再找一次，只在找到「更寬」且讀得到百分比的結果才採用；
        被遮住的那幾格只會找到更窄的，不會誤蓋掉好的 ROI。
        """
        now = time.monotonic()
        if now - self._widen_checked_at < WIDEN_CHECK_SEC:
            return
        self._widen_checked_at = now
        self._refit_roi(require_wider=True)

    def _refit_roi(self, require_wider: bool) -> bool:
        """重新定位經驗值欄位，條件符合才換掉目前的 ROI。

        ``require_wider``：只接受更寬的（讀得到時的定期檢查）。不要求更寬時改成要求
        看得到綠色 ``]``，代表找到的是完整的欄位而不是被擋住的一截。

        定期檢查只看目前欄位附近：讀得到就表示欄位還在原地，要確認的只是左右有沒有更寬。
        整個畫面下方重掃一次在瀏覽器裡要一秒多，每 10 秒整頁就卡一下（祈禱倒數也跟著停）。
        讀不到時（``require_wider=False``）欄位可能真的跑掉了，才整個重找。
        """
        frame = self.capturer.frame
        roi = self.cfg.reader.exp_roi
        if frame is None or not roi.is_set():
            return False
        current = self._current_rect()
        if require_wider and current is not None:
            found = locate_exp_field(frame, self.exp_templates, near=current,
                                     first_try=(self.cfg.reader.threshold, self.cfg.reader.invert))
        else:
            found = locate_exp_field(frame, self.exp_templates)
        if found is None or not found.confident:
            return False
        left, _top, right, _bottom = current or (0, 0, 0, 0)
        if require_wider:
            if found.rect[2] - found.rect[0] <= right - left:
                return False
        elif self.require_bracket and not closing_bracket_columns(frame, found.rect, scale=self.ui_scale):
            return False
        self.cfg.reader.exp_roi = found.roi
        self.cfg.reader.threshold = found.threshold
        self.cfg.reader.invert = found.invert
        self.cfg.reader.ink_color = None
        self.rect = found.rect
        return True

    # ---------------------------------------------------------------- 身分

    def _scan_identity(self) -> None:
        """每格掃等級；角色名只有在像素變了、且距上次夠久才重辨識。

        跟桌面版一樣，等級走「模板優先、認不出才 OCR」：OCR 的結果會教給模板，
        之後都走快路。
        """
        frame = self._frame()
        rect = self._to_native(self._current_rect())
        if frame is None or rect is None:
            return
        found = ident.scan(frame, None, exp_rect=rect, map_rect=self._minimap_body)
        # 版面只有換解析度才會變，所以找到過的位置要記住；某一格沒掃到（色鍵被特效蓋住、
        # 名牌被遮一下）就清掉，頁面會每隔幾秒閃一次「等待定位」。
        size = (int(frame.shape[1]), int(frame.shape[0]))
        if size != self._rois_size:
            self._rois = dict(EMPTY_ROIS)
            self._rois_size = size
            self._forget_minimap()
            self.map_watcher = ident.MapWatcher()
            self._seen_map_id = self._map_candidate = ""
        job_rect, name_rect = _band_rects(found.name_rect, found.name_image)
        for key, value in (("level", found.level_rect), ("job", job_rect), ("name", name_rect)):
            if value is not None:
                self._rois[key] = value

        zone = found.zone
        reader = self.level_reader
        if zone is not None and self.ui is not None:
            # 介面放大：方塊在縮小的畫面上找，數字回原尺寸的畫面上切、上讀（縮小的會縮壞）。
            source = self.capturer.frame
            zone = ident.cut_level_zone(source, uiscale.inner_rect(zone.rect, self.ui.scale,
                                                                   source.shape[1], source.shape[0]))
            reader = self._level_active
        if zone is not None and zone.digits:
            value = reader.read_templates(zone)
            if value is not None and value < self._level_floor():
                value = None        # 等級不會降：模板認錯了，交給 OCR
            if value is not None:
                self.level = value
            elif self._ocr_ready and self._level_may_retry(zone.shape_key):
                self._request_level(zone)

        if found.name_image is not None and self._ocr_ready:
            self._maybe_request_character(found.name_image)

        self._scan_map(frame, found)

    @property
    def _level_active(self) -> ident.LevelReader:
        if self.ui is None:
            return self.level_reader
        key = round(self.ui.scale, 3)
        if key not in self._level_scaled:
            self._level_scaled[key] = ident.LevelReader(
                uiscale.LayeredTemplates(self.level_reader.templates, self.ui.scale))
        return self._level_scaled[key]

    def _forget_minimap(self) -> None:
        self._minimap_body = None
        self._rois["map"] = None
        self._map_misses = 0

    def _scan_map(self, frame: np.ndarray, found) -> None:
        if self._minimap_body is None:
            if self._ocr_ready:
                self._maybe_search_minimap(frame)
            else:
                self.map_status = "等待文字辨識引擎載入"
            return
        if not found.map_id:
            # 面板還記著卻讀不到名稱區：連續幾格才算面板不見了（換圖的讀取畫面也會短暫讀不到）。
            self._map_misses += 1
            if self._map_misses >= MAP_LOST_TICKS:
                self._forget_minimap()
            return
        self._map_misses = 0
        self._rois["map"] = found.map_rect
        if self.map_watcher.feed(found.map_id, found.map_image):
            self._seen_map_id = self.map_watcher.map_id
        self._settle_map()
        # 有清單時，沒讀到滿分就隔一陣子重讀（OCR 在這個字級下每次結果會跳動，換圖當下
        # 剛好讀壞名字就會一路錯下去；桌面版 _maybe_refresh_map_name 同一個理由）。
        if self._seen_map_id and self._ocr_ready and self._map_scores.get(self._seen_map_id, -1.0) < (
            1.0 if self.map_vocab else 0.0
        ):
            self._maybe_request_map_name()

    def _maybe_search_minimap(self, frame: np.ndarray) -> None:
        now = time.monotonic()
        if now - self._minimap_searched_at < MINIMAP_SEARCH_INTERVAL_SEC:
            return
        if any(key.startswith("title:") for key in self._ocr_inflight):
            return
        self._minimap_searched_at = now
        height, width = frame.shape[:2]
        region = frame[: int(height * ident.MINIMAP_SEARCH_H), : int(width * ident.MINIMAP_SEARCH_W)]
        bars = [rect for rect, _fill in panels.find_title_bars(region)][:MINIMAP_MAX_BARS]
        if not bars:
            self.map_status = "畫面左上角找不到白底標題列：小地圖是否已展開、有沒有被遮住？"
            return
        self.map_status = f"找到 {len(bars)} 條標題列，辨識文字中…"
        images = []
        for left, top, right, bottom in bars:
            crop = panels.title_crop(frame, (left, top, right, bottom))
            images.append([_png_data_url(ocr.prepare(crop, scale=s, bright_text=False))
                           for s in MINIMAP_TITLE_SCALES])
        self._request_ocr("title:minimap", "text", images,
                          {"bars": bars, "size": (int(width), int(height))})

    def _finish_minimap_search(self, ctx: dict, texts) -> None:
        """哪一條標題列讀起來像「小地圖」，它底下就是名稱區所在的內容區。"""
        frame = self._frame()
        if not texts or frame is None:
            self.map_status = "標題列的文字辨識沒有回答"
            return
        height, width = frame.shape[:2]
        if ctx["size"] != (int(width), int(height)):
            return      # 辨識途中換了解析度，座標已經作廢
        for (left, top, right, bottom), candidates in zip(ctx["bars"], texts):
            for text in candidates:
                # Tesseract 的 chi_tra 會在字與字之間補空白、把框線讀成「|」（實測 "| 小 地 圖 |"），
                # 只留文字本身才配得上。
                title, _score = panels.match_title("".join(c for c in (text or "") if c.isalnum()))
                if title == MINIMAP_TITLE:
                    self._minimap_body = (
                        max(0, left - panels.BODY_PAD_LEFT),
                        bottom,
                        min(width, right + panels.BODY_PAD_RIGHT),
                        min(height, bottom + panels.BODY_HEIGHT),
                    )
                    self._map_misses = 0
                    self.map_status = ""
                    return
        read = [(c[0] if c else "") for c in texts]
        self.map_status = "標題列讀到「" + "」「".join(t.replace("\n", "")[:8] for t in read) + "」，都不是「小地圖」"

    def _maybe_request_map_name(self) -> None:
        image = self.map_watcher.image
        now = time.monotonic()
        if image is None:
            return
        # 換到新的地圖指紋立刻送辨識，不要被上一張圖的 5 秒重試冷卻卡住；只有重試同一張才節流。
        if self._seen_map_id == self._map_checked_id and now - self._map_name_checked_at < MAP_NAME_RETRY_SEC:
            return
        if any(key.startswith("map:") for key in self._ocr_inflight):
            return
        bands = ident.text_bands(image)
        if not bands:
            return
        self._map_name_checked_at = now
        self._map_checked_id = self._seen_map_id
        # 名稱區通常是兩行（地區／地圖名），分行辨識跟角色名一樣比較穩。
        images = [
            [_png_data_url(ocr.prepare(image[top:bottom], scale=s)) for s in MAP_OCR_SCALES]
            for top, bottom in bands[:2]
        ]
        bars = trailing_numeral_bars(image, bands[min(1, len(bands) - 1)])
        self._request_ocr(
            f"map:{self._seen_map_id}", "text", images, {"map_id": self._seen_map_id, "bars": bars}
        )

    def _finish_map_name(self, ctx: dict, texts) -> None:
        raw_lines = [
            [ocr.tidy(c).replace("\n", "") for c in (candidates or [])]
            for candidates in (texts or [])
        ]
        best_lines = [max(cands, key=len, default="") for cands in raw_lines]
        best_lines = [line for line in best_lines if line]
        if not best_lines:
            return
        map_id = ctx["map_id"]
        if self.map_vocab:
            # 每個倍率各跑一次 mapvocab 比對並投票（避免單一倍率多讀一個雜訊字元靠長度勝出，
            # 尤其「10-2區域」vs「10-1區域」只差一碼）。
            guesses = []
            scale_count = max((len(cands) for cands in raw_lines), default=0)
            for idx in range(scale_count):
                joined = "".join(cands[idx] for cands in raw_lines if idx < len(cands) and cands[idx])
                if joined:
                    g = mapvocab.identify(joined, self.map_vocab)
                    if g.full_name:
                        guesses.append(g)
            combined_longest = mapvocab.identify("".join(best_lines), self.map_vocab)
            if combined_longest.full_name:
                guesses.append(combined_longest)
            if not guesses:
                return
            votes = Counter(g.full_name for g in guesses)
            top_score = max(g.score for g in guesses)
            # 在最高分附近（容許 0.02 內）優先採多數倍率一致的答案，再比最高分。
            guess = max(
                guesses,
                key=lambda g: (g.score >= top_score - 0.02, votes[g.full_name], g.score, g.lead),
            )
            if not guess.full_name or guess.score <= self._map_scores.get(map_id, -1.0):
                return      # 這次沒有比上次好，保留原本的
            name, score = guess.full_name, guess.score
            fixed = _fix_numeral(guess, ctx.get("bars", 0), self.map_vocab)
            if fixed:
                name, score = fixed, 1.0
        else:
            name, score = " · ".join(best_lines), 0.0
        self._map_names[map_id] = name
        self._map_scores[map_id] = score
        if map_id == self.map_id:
            self.map_name = name
        if map_id == self._seen_map_id:
            self._settle_map()

    def _map_is_near(self, old: str, new: str) -> bool:
        """從 old 走得到 new 嗎（MAP_NEAR_HOPS 個傳送點以內，或 old 的回村地圖）。沒有資料可查就當作可以。"""
        if not self._map_near or old not in self._map_near:
            return True
        return new in self._map_near[old]

    def _settle_map(self) -> None:
        """小地圖這一格的指紋跟名字，決定要不要換掉確認過的地圖。"""
        seen = self._seen_map_id
        if not seen:
            return
        name = self._map_names.get(seen, "")
        if seen == self.map_id or not self.map_id or not self.map_name:
            # 同一個指紋（名字重讀變好）、或還沒有確認過的地圖
            self.map_id, self.map_name = seen, name or (self.map_name if seen == self.map_id else "")
            self._map_candidate = ""
            return
        if not name:
            return      # 新指紋的名字還沒讀出來：先當作還在原地
        if name == self.map_name:
            # 同一張圖換了指紋（框框偏 1px、半透明底下的場景）：沿用原本的，頁面的分段才不會斷
            self._map_candidate = ""
            return
        now = time.monotonic()
        if self._map_free or self._map_is_near(self.map_name, name):
            self._accept_map(seen, name)
            return
        if self._map_candidate != seen:
            self._map_candidate = seen
            self._map_candidate_since = now
            self._notices.append(f"小地圖讀到「{name}」，離「{self.map_name}」太遠，先當作還在原地。")
        elif now - self._map_candidate_since >= MAP_CONFIRM_SEC:
            self._accept_map(seen, name)

    def _accept_map(self, seen: str, name: str) -> None:
        self.map_id, self.map_name = seen, name
        self._map_candidate = ""
        self._map_free = False

    # ---------------------------------------------------------------- 楓幣

    def _scan_meso(self) -> None:
        frame = self._frame()
        if frame is None:
            return
        now = time.monotonic()
        rect = self._meso_rect
        if rect is not None and not mesovision.box_still_there(frame, rect):
            self._meso_misses += 1
            if self._meso_misses >= MESO_LOST_TICKS:
                self._meso_rect = rect = None
        elif rect is not None:
            self._meso_misses = 0
        if rect is None and now - self._meso_searched_at >= MESO_SEARCH_INTERVAL_SEC:
            self._meso_searched_at = now
            rect = self._meso_rect = mesovision.find_meso_box(frame, cut=self._cut_meso)
            self._meso_misses = 0

        value = None
        zone = self._cut_meso(rect) if rect is not None and self._meso_misses == 0 else None
        if zone is not None:
            value = self._meso_active.read_templates(zone)
            self._meso_raw = f"{value:,}" if value is not None else zone.pattern.replace("D", "?")
            if value is None and zone.well_formed and self._ocr_ready and self._meso_may_retry(zone):
                self._request_meso(zone)
        else:
            self._meso_raw = ""
        self.meso.feed(now, value)

    def _cut_meso(self, rect):
        """切楓幣框裡的字。``rect`` 是 ``_frame()`` 上的框；介面放大時改到原尺寸的畫面上切（縮小的會縮壞）。"""
        if self.ui is None:
            return mesovision.cut_zone(self._frame(), rect)
        source = self.capturer.frame
        height, width = source.shape[:2]
        return mesovision.cut_zone(source, uiscale.inner_rect(rect, self.ui.scale, width, height))

    @property
    def _meso_active(self):
        if self.ui is None:
            return self.meso_reader
        key = round(self.ui.scale, 3)
        if key not in self._meso_scaled:
            self._meso_scaled[key] = mesovision.MesoReader(
                uiscale.LayeredTemplates(self.meso_reader.templates, self.ui.scale))
        return self._meso_scaled[key]

    def _meso_key(self, zone) -> str:
        return hashlib.blake2s(zone.shape_key.encode(), digest_size=6).hexdigest()

    def _meso_may_retry(self, zone) -> bool:
        if self._meso_ocr_misses.get(self._meso_key(zone), 0) < OCR_RETRY_LIMIT:
            return True
        return time.monotonic() - self._meso_last_try >= LEVEL_SLOW_RETRY_SEC

    def _request_meso(self, zone) -> None:
        if any(key.startswith("meso:") for key in self._ocr_inflight):
            return      # 錢一直在變，同時只問一件就好；問完下一格自然會問新的
        image = mesovision.ocr_image(zone)
        images = [_png_data_url(ocr.prepare(image, scale=s, bright_text=False, contrast=True))
                  for s in MESO_OCR_SCALES]
        # 讀取器跟著一起記：OCR 回來之前介面倍率可能變了，字形要教給切出它的那一個。
        self._request_ocr(f"meso:{self._meso_key(zone)}", "digits", images, {"zone": zone, "reader": self._meso_active})

    def _finish_meso(self, zone, texts, reader=None) -> None:
        """跟等級同一套規矩：位數對的答案至少兩個、而且全部一致才信，信了就教給模板。"""
        self._meso_last_try = time.monotonic()
        expected = len(zone.digits)
        raw = ["".join((t or "").translate(ident._DIGIT_LOOKALIKES).split()) for t in texts or []]
        exact = [t for t in raw if t.isdigit() and len(t) == expected]
        key = self._meso_key(zone)
        if len(exact) < 2 or len(set(exact)) != 1:
            self._meso_ocr_misses[key] = self._meso_ocr_misses.get(key, 0) + 1
            return
        self._meso_ocr_misses.pop(key, None)
        value = int(exact[0])
        reader = reader if reader is not None else self.meso_reader
        self._teach("meso", reader.templates, lambda: reader.teach(zone, value), value)

    # ---------------------------------------------------------------- 神聖祈禱

    def _scan_prayer(self) -> None:
        self._prayer_read = None
        if not self.prayer.enabled:
            return
        frame = self._frame()
        if frame is None:
            return
        now = self._frame_at if self._frame_at is not None else time.monotonic()
        found = self._find_prayer_icon(frame, now)
        if found is None:
            self._prayer_icon = None
            self.prayer.feed(now, seen=False)
            return
        self._prayer_icon = found[:2]
        read = self._read_prayer_scaled(found) if self.ui is not None else None
        if read is None:
            read = prayervision.read_timer(frame, self._prayer_icon)
        if read is None:
            self.prayer.feed(now, seen=False)
            return
        self._prayer_read = {"score": round(found[2], 3), "kind": read.kind, "value": read.value,
                             "match": round(read.score, 3), "margin": round(read.margin, 3), "yellow": read.yellow}
        seconds = read.value if read.kind == prayervision.SECONDS else None
        self.prayer.feed(now, seen=True, kind=read.kind, seconds=seconds, score=read.score)

    def _read_prayer_scaled(self, found):
        """介面放大時，回原尺寸的畫面讀數字（``prayer.read_timer`` 的 ``scale``）。

        縮小的畫面上數字的筆畫會被縮壞（「37」讀成「27」），所以縮小的畫面只拿來找圖示。圖示在縮小畫面上的
        位置沒變就沿用上一格對好的取樣起點（仍然對得上才用），變了才重新對。對不上回傳 None（改讀縮小的）。
        """
        source = self.capturer.frame
        scale = self.ui.scale
        icon = found[:2]
        lock = self._prayer_lock
        if lock is not None and lock[0] == icon:
            pixels = uiscale.sample(source, scale, np.arange(prayervision.ICON_H), np.arange(prayervision.ICON_W),
                                    lock[1][1], lock[1][0])
            if pixels is None or prayervision.icon_score(pixels) < prayervision.MATCH_MIN_SCORE:
                lock = None
        else:
            lock = None
        if lock is None:
            self._prayer_phases = None
            located = prayervision.locate_scaled(source, (icon[0] * scale, icon[1] * scale), scale)
            if located is None:
                self._prayer_lock = None
                return None
            lock = (icon, located[:2])
        self._prayer_lock = lock
        read = prayervision.read_timer(source, lock[1], scale, hint=self._prayer_phases)
        self._prayer_phases = read.phases if read is not None else None
        return read

    def _find_prayer_icon(self, frame: np.ndarray, now: float) -> tuple[int, int, float] | None:
        """上一格的位置 → 上次看到的那一列 → 最上面那一排，都沒有才隔一陣子大範圍找一次。"""
        size = (int(frame.shape[1]), int(frame.shape[0]))
        if size != self._prayer_size:       # 視窗大小變了，記下的位置全部作廢
            self._prayer_size = size
            self._prayer_icon = self._prayer_row = None
            self._prayer_wide_at, self._prayer_wide_misses = float("-inf"), 0
        wide = now - self._prayer_wide_at >= self._prayer_wide_interval()
        found = prayervision.find_icon(frame, hint=self._prayer_icon, wide=wide, row=self._prayer_row)
        if found is not None:
            self._prayer_row = found[1]
            self._prayer_wide_misses = 0
        elif wide:
            self._prayer_wide_at = now
            self._prayer_wide_misses += 1
        return found

    def _prayer_wide_interval(self) -> float:
        extra = max(0, self._prayer_wide_misses - PRAYER_WIDE_QUICK_TRIES)
        return min(PRAYER_WIDE_SEARCH_MAX_SEC, PRAYER_WIDE_SEARCH_SEC * 2 ** min(extra, 6))

    def _prayer_payload(self) -> dict:
        snap = self.prayer.snapshot(time.monotonic())
        # read 只給「匯出祈禱樣本」對照用：這一格圖示比對的分數、讀到的是哪一種（秒數、分鐘、沒數字、
        # 讀不出來）、數值、數字有多像、比第二像的高多少。
        return {"status": snap.status, "remaining": snap.remaining, "read": self._prayer_read}

    def _prayer_rect(self) -> list[int] | None:
        if self._prayer_icon is None:
            return None
        left, top = self._prayer_icon
        return [left, top, left + prayervision.ICON_W, top + prayervision.ICON_H]

    # ---------------------------------------------------------------- 經驗加倍券

    def _scan_coupon(self) -> None:
        """buff 那一排有沒有經驗加倍券、幾倍。

        背包裡的加倍券跟 buff 的圖示一樣，所以只在 buff 那一排找：那一排的高度從小地圖（貼著遊戲畫面頂端）
        推出來，沒有小地圖就看祈禱圖示那一列，都沒有就只看畫面最上面（``vision/expcoupon.py``）。
        """
        self._coupon_read = None
        frame = self._frame()
        if frame is None:
            return
        now = self._frame_at if self._frame_at is not None else time.monotonic()
        if self._coupon_icon is None and now - self._coupon_searched_at < COUPON_SEARCH_SEC:
            self.coupon.feed(now, None)
            return
        anchor = None
        if self._minimap_body is not None:
            anchor = couponvision.expected_top(self._minimap_body[1])
        elif self._prayer_row is not None:
            anchor = self._prayer_row
        if self.ui is None:
            found = couponvision.find(frame, hint=self._coupon_icon, anchor=anchor)
        else:
            # 縮小的畫面上圖示與倍率字樣都會被縮壞一點：門檻放低先找，再回原尺寸的畫面確認、認倍率。
            found = couponvision.find(frame, hint=self._coupon_icon, anchor=anchor,
                                      min_score=couponvision.SCALED_FIND_SCORE)
            if found is not None:
                found = couponvision.read_scaled(self.capturer.frame, found, self.ui.scale)
        if found is None:
            if self._coupon_icon is None:
                self._coupon_searched_at = now
            self._coupon_icon = None
            self.coupon.feed(now, None)
            return
        self._coupon_icon = (found.left, found.top)
        self._coupon_read = {"score": round(found.score, 3), "factor": found.factor,
                             "labels": {str(k): v for k, v in found.label_scores.items()}}
        self.coupon.feed(now, found.factor)

    def _coupon_payload(self) -> dict:
        snap = self.coupon.snapshot(self._frame_at if self._frame_at is not None else time.monotonic())
        return {"factor": snap.factor, "elapsed": snap.elapsed, "read": self._coupon_read}

    def _coupon_rect(self) -> list[int] | None:
        if self._coupon_icon is None:
            return None
        left, top = self._coupon_icon
        return [left, top, left + couponvision.ICON_W, top + couponvision.ICON_H]

    def _meso_payload(self) -> dict:
        snap = self.meso.snapshot()
        if self._meso_rect is None:
            status = "打開背包視窗才會計算楓幣"
        elif not snap.visible:
            status = "楓幣欄位讀不到（被擋住，或正在學新的數字字形）"
        else:
            status = ""
        signed = lambda v: "--" if v is None else (f"+{v:,.0f}" if v > 0 else f"{v:,.0f}")  # noqa: E731
        return {
            "located": self._meso_rect is not None,
            "visible": snap.visible,
            "status": status,
            "raw": self._meso_raw,
            "current": format_exp(snap.current),
            "per_hour": signed(snap.per_hour),
            "per_half_hour": signed(snap.per_hour / 2 if snap.per_hour is not None else None),
            "average": signed(snap.average),
            "recent": signed(snap.recent_gain),
            "total": signed(snap.cum_net) if snap.current is not None else "--",
            "tracked_text": format_elapsed(snap.tracked_sec),
            "cum_net": snap.cum_net,
            "tracked_sec": snap.tracked_sec,
        }

    def _request_level(self, zone) -> None:
        images = [_png_data_url(ocr.prepare(zone.image, scale=s, contrast=True)) for s in LEVEL_OCR_SCALES]
        self._request_ocr(f"level:{zone.shape_key}", "digits", images, {"zone": zone, "reader": self._level_active})

    def _maybe_request_character(self, image: np.ndarray) -> None:
        now = time.monotonic()
        if now - self._character_checked_at < CHARACTER_RECHECK_SEC:
            return
        self._character_checked_at = now
        key = ident.fingerprint(image)
        if key == self._character_key and self.character:
            self._rival_name, self._rival_reads = "", 0     # 名牌又是原本那塊：剛才讀到的不像名字是被蓋到
            return
        bands = ident.text_bands(image)
        if not bands:
            return
        self._name_mask = name_mask(image, bands[1] if len(bands) >= 2 else bands[0])
        # 職業在上、角色名在下；兩行靠太近時引擎會黏成一行，所以自己切開各辨識。
        images = [
            [_png_data_url(ocr.prepare(image[top:bottom], scale=s)) for s in CHARACTER_OCR_SCALES]
            for top, bottom in bands[:2]
        ]
        # 使用者修正過這塊名牌：名字照修正的，職業照樣靠 OCR
        self._request_ocr(f"character:{key}", "text", images,
                          {"key": key, "fixed": self._fixed_name(self._name_mask),
                           "break": self._verify_until is not None})

    def _begin_character_verify(self) -> None:
        """經驗值欄位消失後又回來：可能剛換了角色，強制馬上重讀角色名。"""
        if not self._ocr_ready or not self.character or self._pause_verified:
            return
        self._pause_verified = True
        self._verify_until = time.monotonic() + CHARACTER_VERIFY_SEC
        self._character_key = ""
        self._character_checked_at = -CHARACTER_RECHECK_SEC

    def _verifying(self) -> bool:
        if self._verify_until is None:
            return False
        if time.monotonic() >= self._verify_until:
            self._verify_until = None       # OCR 沒回來：當作同一隻，照常接續
            return False
        return True

    def _switch_character(self, old: str, new: str) -> None:
        """換角色：統計整個重新算。兩隻角色的經驗值之間沒有任何關係，接著算只會亂跳。

        版面位置、地圖都留著（同一個視窗、可能同一張圖）；等級下一格會重讀。
        """
        self._restart_tracker()
        self.meso.reset()
        self.level = None
        self._level_misses.clear()
        self.level_status = ""
        self._map_free = True       # 換角色會登入到那隻角色所在的地圖，不檢查遠近
        self._notices.append(f"換角色：{old} → {new}，統計重新計算。")

    def _request_ocr(self, rid: str, kind: str, images: list, ctx: dict) -> None:
        if rid in self._ocr_inflight:
            return
        self._ocr_inflight[rid] = ctx
        self._ocr_outbox.append({"id": rid, "kind": kind, "images": images})

    def ocr_result(self, rid: str, texts_json: str | None) -> None:
        """JS 辨識完交回結果。``texts_json`` 是 JSON；None 代表引擎出錯。"""
        ctx = self._ocr_inflight.pop(rid, None)
        if ctx is None:
            return
        texts = json.loads(texts_json) if texts_json else None
        if rid.startswith("level:"):
            self._finish_level(ctx["zone"], texts, ctx.get("reader"))
        elif rid.startswith("character:"):
            self._finish_character(ctx, texts)
        elif rid.startswith("title:"):
            self._finish_minimap_search(ctx, texts)
        elif rid.startswith("map:"):
            self._finish_map_name(ctx, texts)
        elif rid.startswith("meso:"):
            self._finish_meso(ctx["zone"], texts, ctx.get("reader"))

    def _teach(self, kind: str, templates: TemplateSet, teach, value: int) -> None:
        """教字形，並把真的新加進去的那幾張記下來等頁面回報。"""
        before = len(templates)
        teach()
        if isinstance(templates, uiscale.LayeredTemplates):
            # 介面放大時學的是放大過的字形（各自放大，同一個數字有好幾種長相）：只在這裡用，不回報，
            # 免得混進整理內建字形用的回報裡（回報記的畫面大小分不出是不是這種情況）。
            return
        for template in templates.added_since(before):
            self._learned.append({"kind": kind, **pack(template), "value": str(value)})

    def _level_may_retry(self, key: str) -> bool:
        """連續讀不出來幾次之後改成慢慢重試，而不是永遠放棄。

        永遠放棄的話，剛開頁面那幾格（串流還在編碼、畫面糊）失敗三次，等級就一輩子
        顯示 --，直到字形剛好變了才再試。
        """
        if self._level_misses.get(key, 0) < OCR_RETRY_LIMIT:
            return True
        return time.monotonic() - self._level_last_try >= LEVEL_SLOW_RETRY_SEC

    def _finish_level(self, zone, texts, reader=None) -> None:
        """每個倍率各給一個答案，同樣位數的答案至少兩個一致才採用。

        位數用 ``zone.digits``（色鍵切出來的字形數）當基準：Tesseract 在糊掉的畫面上常
        只回答半個數字（實測 59 在 8 倍讀成 9），這種答案位數不對，直接當作沒回答，
        而不是讓它否決其他倍率的正確答案。
        位數對卻互相矛盾的才算分歧：全部一致才拿來教模板；不一致時，票數最多的答案至少兩票、
        而且贏過其他答案，只在還不知道等級（或剛好升一級）時採用，不教模板、之後慢慢重試。
        實測 72 在 1366x768 的小視窗讀成 72 / 72 / 52 / 22，以前全部一致才採用，等級就一直讀不出來。
        """
        self._level_last_try = time.monotonic()
        expected = len(zone.digits)
        # 兩位數之間的縫比較寬，Tesseract 常把 56 讀成 "5 6"；數字中間的空白一律拿掉，
        # 不然這個倍率就被當成不是數字，剩下的答案湊不到兩個。
        raw = ["".join((t or "").translate(ident._DIGIT_LOOKALIKES).split()) for t in texts or []]
        valid = [int(t) for t in raw if t.isdigit() and 1 <= int(t) <= ident.MAX_LEVEL]
        exact = [v for v in valid if len(str(v)) == expected]
        self.level_status = "OCR：" + " / ".join(t or "空" for t in raw)
        # 位數對的答案優先；一個都沒有時，全體一致的答案仍採用但不拿來教模板
        # （字形切分很可能是錯的，教進去會記住錯字形）。
        # 等級不會降：比這隻角色以前的等級（或這次已經讀到的）低的答案都是讀錯，先剔除再投票。
        # 實測 72 讀成 72 / 72 / 52 / 22，以前的紀錄是 71，剔除後剩下的全部一致。
        floor = self._level_floor()
        exact = [v for v in exact if v >= floor]
        valid = [v for v in valid if v >= floor]
        answers = Counter(exact or valid).most_common()
        key = zone.shape_key
        value, votes = answers[0] if answers else (None, 0)
        unanimous = len(answers) == 1
        clear = votes >= 2 and (unanimous or answers[1][1] < votes)
        # 意見分歧時不拿來改掉已知的等級（除了升一級），免得模糊的一格把 72 改成 22
        if not clear or (not unanimous and self.level is not None and value != self.level + 1):
            self._level_misses[key] = self._level_misses.get(key, 0) + 1
            return
        self.level_status = ""
        self.level = value
        if not unanimous:
            # 沒教模板，下一格還是會走 OCR；當作已經試過幾次，改成慢慢重試
            self._level_misses[key] = OCR_RETRY_LIMIT
            return
        self._level_misses.pop(key, None)
        if exact:
            reader = reader if reader is not None else self.level_reader
            self._teach("level", reader.templates, lambda: reader.teach(zone, value), value)

    def _finish_character(self, ctx: dict, texts) -> None:
        """``texts`` 是 [[行1各倍率], [行2各倍率]]：職業那行取字數最多的，名字那行各倍率投票。"""
        came_back = bool(ctx.get("break")) or self._verify_until is not None    # 剛經過選角畫面（欄位消失又回來）
        self._verify_until = None
        if not texts:
            return      # 讀不到就保留上一次的結果，不要把已知的名字洗掉
        lines = []
        for i, candidates in enumerate(texts):
            if i == len(texts) - 1:
                best = vote_name(candidates)
            else:
                best = max((ocr.tidy(c).replace("\n", "") for c in candidates), key=len, default="")
            if best:
                lines.append(best)
        if not lines:
            return
        name = ctx.get("fixed") or (lines[1] if len(lines) >= 2 else lines[0])
        old = self.character
        switched = bool(old) and not _same_character(old, name)
        if switched and not came_back:
            # 沒經過選角畫面（經驗值欄位一直都在）：多半是名牌被蓋到讀錯，同一個名字連續讀到才信
            if self._rival_name and _same_character(self._rival_name, name):
                self._rival_reads += 1
            else:
                self._rival_name, self._rival_reads = name, 1
            if self._rival_reads < CHARACTER_CONFIRM_READS:
                if self._rival_reads == 1:
                    self._notices.append(f"名牌讀到「{name}」，但沒經過選角畫面，先當作還是「{old}」。")
                return
        self._rival_name, self._rival_reads = "", 0
        if switched:
            self._switch_character(old, name)
            self.job = ""
        if len(lines) >= 2:
            guess = jobvocab.identify(lines[0])
            # 配不上清單時不要蓋掉已經讀對的職業；還沒有職業時才照原文存。
            self.job = guess.name if guess.matched or not self.job else self.job
        self.character = name
        self._character_key = ctx["key"]

    def _take_notices(self) -> list[str]:
        notices, self._notices = self._notices, []
        return notices

    def _take_learned(self) -> list[dict]:
        learned, self._learned = self._learned, []
        return learned

    def _take_ocr_outbox(self) -> list[dict]:
        outbox, self._ocr_outbox = self._ocr_outbox, []
        return outbox

    def _current_rect(self) -> tuple[int, int, int, int] | None:
        """用目前這張畫面的尺寸重算欄位位置。ROI 是距底部中央的偏移，視窗縮放後
        reader 仍讀得到，但定位時記下的像素座標已經過期；拿舊座標去畫放大圖會是空的。"""
        frame = self.capturer.frame
        roi = self.cfg.reader.exp_roi
        if frame is None or not roi.is_set():
            return self.rect
        return roi.to_pixels(int(frame.shape[1]), int(frame.shape[0]))

    def _payload(self, snapshot, raw_exp: str = "") -> str:
        frame = self.capturer.frame
        rect = self._current_rect()
        data = {
            "located": self.reader is not None,
            "message": self.message,
            "rect": list(rect) if rect else None,
            "frame_size": [int(frame.shape[1]), int(frame.shape[0])] if frame is not None else None,
            "view": self.view.to_dict() if self.view is not None else None,
            "ui_scale": round(self.ui.scale, 4) if self.ui is not None else None,
            "raw_exp": raw_exp,
            "level": self.level,
            "job": self.job,
            "character": self.character,
            "map_name": self.map_name,
            "map_id": self.map_id,
            "epoch": self.epoch,
            "level_status": self.level_status if self.level is None else "",
            "map_status": self.map_status if self._minimap_body is None else "",
            "meso": self._meso_payload(),
            "prayer": self._prayer_payload(),
            "coupon": self._coupon_payload(),
            "ocr": self._take_ocr_outbox(),
            "notices": self._take_notices(),
            "learned": self._take_learned(),
            # 經驗值以外的位置是在縮小後的畫面上找的（介面放大時），換回頁面手上那張的座標。
            "rois": {"exp": list(rect) if rect else None,
                     "meso": self._to_source(self._meso_rect),
                     "prayer": self._to_source(self._prayer_rect()),
                     "coupon": self._to_source(self._coupon_rect()),
                     **{k: self._to_source(v) if v else None for k, v in self._rois.items()}},
        }
        if snapshot is None:
            data["state"] = "等待經驗值欄位"
            return json.dumps(data, ensure_ascii=False)

        recent = snapshot.rates.get(RATE_WINDOW_SEC)
        per_hour = recent.exp_per_hour if recent else None
        average = (
            snapshot.cum_net / (snapshot.active_sec / 3600.0) if snapshot.active_sec > 0 else None
        )
        k = self.boost
        scaled = lambda v: v * k if v is not None else None  # noqa: E731
        stats = {
            "per_hour": format_rate(scaled(per_hour)),
            "per_half_hour": format_exp(per_hour * k / 2 if per_hour is not None else None),
            "total": format_exp(snapshot.cum_net * k),
            "average": format_rate(scaled(average)),
            "recent": format_exp(scaled(recent.exp_gained) if recent and recent.valid else None),
            # 換算成「目前等級所需經驗」的百分比，比純數字直觀；需要經驗量未知時為 "--"。
            "pct": {
                "per_hour": _pct_of(scaled(per_hour), snapshot.need, "/hr"),
                "per_half_hour": _pct_of(per_hour * k / 2 if per_hour is not None else None, snapshot.need),
                "average": _pct_of(scaled(average), snapshot.need, "/hr"),
                "recent": _pct_of(scaled(recent.exp_gained) if recent and recent.valid else None, snapshot.need),
                "total": _pct_of(snapshot.cum_net * k, snapshot.need),
            },
            "recent_valid": bool(recent and recent.valid),
            "window_text": _window_label(RATE_WINDOW_SEC),
            "span_text": format_elapsed(recent.span_sec) if recent and recent.valid else "--",
        }
        data.update({
            "state": STATE_LABELS.get(snapshot.state, snapshot.state),
            "state_key": snapshot.state,
            "exp_abs": snapshot.exp_abs,
            "exp_pct": snapshot.exp_pct,
            "need": snapshot.need,
            "remaining": snapshot.remaining,
            "exp_text": format_exp(snapshot.exp_abs),
            "need_text": format_exp(snapshot.need),
            "active_text": format_elapsed(snapshot.active_sec),
            "idle_text": format_elapsed(snapshot.idle_sec),
            "eta_text": _format_eta(snapshot.eta_sec / k if snapshot.eta_sec is not None else None),
            "eta_window": _window_label(snapshot.eta_window) if snapshot.eta_sec else "",
            "stats": stats,
            # 存檔用的原始數字；畫面上的字串格式化過，不能拿來存。
            "totals": {
                "cum_net": snapshot.cum_net,
                "active_sec": snapshot.active_sec,
                "idle_sec": snapshot.idle_sec,
                "average": average,
            },
            "samples": snapshot.samples,
            "misses": snapshot.misses,
            "consecutive_misses": snapshot.consecutive_misses,
            "levelups": snapshot.levelups,
            "deaths": snapshot.deaths,
        })
        return json.dumps(data, ensure_ascii=False)


def clean_name(text: str) -> str:
    """角色名裡不會有的東西拿掉：空白、標點、控制字元（OCR 常在字旁邊多讀一個逗點或句點）。"""
    return "".join(ch for ch in text if unicodedata.category(ch)[0] not in "PZC")


def vote_name(candidates) -> str:
    """名字那一行各倍率的讀法投票，回最可信的一個；全都讀不到回空字串。

    以前取字數最多的，結果多讀一個逗點的那個倍率反而勝出（「,卍米糕玄師寢」）。現在先拿掉標點，
    有兩個以上倍率讀得一樣就用它；都不一樣時，字數相同的那幾個逐字投票；再不行才取最長的。
    """
    names = [clean_name(ocr.tidy(c or "")) for c in candidates]
    names = [n for n in names if n]
    if not names:
        return ""
    best, votes = Counter(names).most_common(1)[0]
    if votes >= 2:
        return best
    length, same = Counter(len(n) for n in names).most_common(1)[0]
    if same >= 2:
        group = [n for n in names if len(n) == length]
        return "".join(Counter(chars).most_common(1)[0][0] for chars in zip(*group))
    return max(names, key=len)


def name_mask(image: np.ndarray, band: tuple[int, int]) -> np.ndarray | None:
    """名字那一行的墨跡（文字覆蓋率過半的像素），裁到剛好包住字；沒有字回 None。"""
    top, bottom = band
    mask = ocr.coverage(image[top:bottom]) >= 0.5
    if not mask.any():
        return None
    ys = np.flatnonzero(mask.any(axis=1))
    xs = np.flatnonzero(mask.any(axis=0))
    return mask[ys[0]:ys[-1] + 1, xs[0]:xs[-1] + 1]


def masks_match(a: np.ndarray, b: np.ndarray, tolerance: float = NAME_FIX_TOLERANCE) -> bool:
    """兩塊墨跡是不是同一個名字：大小最多差一個像素，錯開一個像素以內對齊後不一樣的像素夠少。"""
    if abs(a.shape[0] - b.shape[0]) > 1 or abs(a.shape[1] - b.shape[1]) > 1:
        return False
    h, w = max(a.shape[0], b.shape[0]) + 2, max(a.shape[1], b.shape[1]) + 2
    base = np.zeros((h, w), dtype=bool)
    base[1:1 + a.shape[0], 1:1 + a.shape[1]] = a
    allowed = tolerance * max(int(a.sum()), int(b.sum()))
    for dy in range(3):
        for dx in range(3):
            moved = np.zeros((h, w), dtype=bool)
            moved[dy:dy + b.shape[0], dx:dx + b.shape[1]] = b
            if int(np.count_nonzero(base ^ moved)) <= allowed:
                return True
    return False


def pack_mask(mask: np.ndarray) -> dict:
    return {"w": int(mask.shape[1]), "h": int(mask.shape[0]), "bits": np.packbits(mask.ravel()).tobytes().hex()}


def unpack_mask(item) -> np.ndarray | None:
    """:func:`pack_mask` 的反向；格式不對回 None（localStorage 裡的東西不一定可信）。"""
    try:
        w, h = int(item["w"]), int(item["h"])
        if not (0 < w <= 400 and 0 < h <= 60):
            return None
        bits = np.unpackbits(np.frombuffer(bytes.fromhex(item["bits"]), dtype=np.uint8))
        if bits.size < w * h:
            return None
        return bits[:w * h].reshape(h, w).astype(bool)
    except (KeyError, TypeError, ValueError):
        return None


def _same_character(a: str, b: str) -> bool:
    """兩次 OCR 讀到的名字是不是同一隻角色（容許錯一兩個字）。"""
    if a == b:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= CHARACTER_SAME_RATIO


def trailing_numeral_bars(image: np.ndarray, band: tuple[int, int]) -> int:
    """數最後一行右端的羅馬數字有幾根直槓（Ⅰ=1、Ⅱ=2、Ⅲ=3），認不出回傳 0。

    Tesseract 會把「Ⅲ」讀成單一個「I」（實測 戰火之地 沼澤地Ⅲ → 沼澤地I），而「沼澤地Ⅰ」
    本身就是清單裡的合法地圖，字串比對無從分辨；但直槓在像素上等距（這個字型是 4 px），
    數得出來。等距這個條件是為了不把前一個漢字的豎筆（距離 3 px）算成多一根。
    """
    top, bottom = band
    luma = ident.to_luma(image)
    mask = (luma >= max(120, int(luma.mean()) + 20))[top:bottom]
    if mask.size == 0 or not mask.any():
        return 0
    counts = mask.sum(axis=0)
    tall = counts >= max(3, int(mask.shape[0] * 0.65))
    last_ink = int(np.flatnonzero(mask.any(axis=0))[-1])
    # 抓出每一道「又高又細」的直槓，記錄起點；最右邊那道必須貼著最後一個有字的欄。
    starts: list[int] = []
    x = last_ink
    while x >= 0:
        if tall[x]:
            end = x
            while x >= 0 and tall[x]:
                x -= 1
            if end - x > 2:
                break
            starts.append(x + 1)
        else:
            x -= 1
            if starts and starts[-1] - x > 5:
                break
    if not starts or last_ink - starts[0] > 2:
        return 0
    bars = 1
    for newer, older in zip(starts, starts[1:]):
        if newer - older != 4:
            break
        bars += 1
    return min(bars, 3)


def _fix_numeral(guess, bars: int, vocab):
    """用像素數出的直槓數，在同一個名稱的 Ⅰ/Ⅱ/Ⅲ 之間改選；沒有對應的就不動。"""
    if not 1 <= bars <= 3:
        return None
    name = mapvocab.clean(guess.name)
    stem = name.rstrip("I")
    have = len(name) - len(stem)
    if not 1 <= have <= 3 or have == bars:
        return None
    street, target = mapvocab.clean(guess.street), stem + "I" * bars
    for record in vocab.records:
        if mapvocab.clean(record.street) == street and mapvocab.clean(record.name) == target:
            return f"{record.street} {record.name}".strip()
    return None


def _band_rects(name_rect, name_image):
    """名牌區塊切出的兩行（職業在上、角色名在下）各自換算成畫面座標。

    OCR 也是照同樣的切法辨識，所以頁面上看到的裁圖就是引擎真正看到的東西。
    """
    if name_rect is None or name_image is None:
        return None, None
    bands = ident.text_bands(name_image)
    left, top, right, _bottom = name_rect
    rects = [(left, top + a, right, top + b) for a, b in bands[:2]]
    if len(rects) < 2:
        return None, (rects[0] if rects else None)
    return rects[0], rects[1]


def _window_label(seconds: int) -> str:
    if seconds >= 3600:
        return f"{seconds // 3600} hr"
    return f"{seconds // 60} min"


def _pct_of(value: float | None, need: int | None, suffix: str = "") -> str:
    if value is None or not need:
        return "--"
    return f"{value / need * 100:.2f}%{suffix}"


def _format_eta(seconds: float | None) -> str:
    if seconds is None:
        return "--"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m"
