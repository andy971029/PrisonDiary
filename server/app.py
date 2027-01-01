"""服刑日誌的後端：收網頁上傳的修練紀錄，存進 SQLite，算排行榜。

只用標準函式庫，放在記憶體與空間都很小的機器（Raspberry Pi 3）上跑：不用裝套件，
資料就是一個 SQLite 檔，備份時複製那個檔就好。

沒有登入也沒有帳號：一筆紀錄只靠網頁給的 uid 辨認，內容不比對。網頁每次開啟都會把手上的
紀錄整批重傳，已經有的 uid 不會再存一次（uid 是網頁從紀錄內容算出來的指紋，同一筆永遠同一個）。
活躍不滿 10 分鐘的紀錄不收（網頁也不會傳）。收下的紀錄不會因為使用者在網頁上刪掉而消失：沒有對外的刪除功能，要拿掉只能直接改資料檔。
uid 與上傳者的 IP 不對外，公開的回應裡都不會出現；只有登入後臺（/admin）才看得到。

後臺：一組帳號密碼存在資料檔的 admin 表（只有一列，帳號明文、密碼存 SHA-256），用
`python3 app.py --set-admin 帳號` 設定。登入後可以看原始紀錄列表、使用者（瀏覽器金鑰）／角色／IP 清單，
也可以發布公告：網頁開啟時抓 /api/notices，把這個瀏覽器還沒看過的公告跳出來（看過的記在瀏覽器裡，以 id 為準）。
登入狀態只放在記憶體（重開服務要重登）；同一個 IP 15 分鐘內登入失敗 5 次就暫時鎖住。

每個瀏覽器有一把自己產生的金鑰，上傳紀錄時帶著；這裡記下每筆紀錄是哪把金鑰傳的（只存雜湊）。
它不是登入，只用來決定誰能幫一個角色設排行榜上的造型：傳過那個角色紀錄的金鑰都可以，
同一個角色在兩台電腦都有紀錄就兩邊都能改，後設的蓋掉先設的。造型只是紙娃娃的零件編號，不是圖片。

數字是瀏覽器自己算好傳上來的，這裡只擋格式不對與明顯不可能的值，擋不了有心造假。

格式對的紀錄都收下，但只有「算數」的才進排行榜：要有等級、職業在合法清單裡、地圖名稱在合法清單裡、
而且不是女神組隊任務的地圖（解任務拿的經驗不算練功）。清單在旁邊的 names.json（scripts/export_server_names.py 產生），
部署時跟這個檔一起複製。不算數的照樣存著，原因記在 status 欄，回應的 uncounted 也會講，之後可以直接查資料檔
找出是哪裡辨識錯；啟動時每一筆都照目前的清單重算一次，所以清單改了，舊紀錄也會跟著進出排行榜。

這裡只出資料，畫面在網站的「排行榜」頁籤（web/index.html）。

診斷快照與問題回報：網頁每結算一段紀錄、或辨識一直讀不到東西時，會把辨識用到的那幾塊畫面（原尺寸的小裁切圖）
與當時的引擎狀態傳上來（/api/snapshots）；使用者按「回報問題」時另外帶整張畫面、描述與 log（/api/reports）。
圖片存在資料檔旁邊的 snapshots/<代碼>/ 資料夾，資料表只記索引。自動快照留 30 天、加起來超過 300 MB 就從最舊的刪；
回報一律不刪。回報另外轉發到 Discord（webhook 網址放在環境變數 PRISONDIARY_DISCORD_WEBHOOK
或這個檔旁邊的 discord_webhook.txt；沒設就只存在這裡）。自動快照只收不出，查看時直接讀資料夾。

回報的處理狀態與對話：每則回報有狀態（已送出 → 處理中 → 處理完畢，後兩個由開發者在後臺改），底下是一串對話
（report_messages：回報者的補充、開發者的回覆、狀態變更的系統訊息，都可以附圖）。回報者用送出時的瀏覽器金鑰
看自己的回報（「我的回報」），沒帶金鑰送的看不到。雙方各自記「看到第幾則」：回報者有沒讀的開發者訊息或狀態變更、
開發者有沒打開過的回報或沒讀的回報者訊息，就各自亮紅點。回報者的補充也轉發到 Discord。

路徑：
    POST   /api/records        {"records": [...]}，回 {"accepted": [uid], "rejected": [{uid, reason}], "uncounted": [{uid, reason}]}
                               rejected 是格式不對、沒存的；uncounted 是存了但不算排行榜的（也在 accepted 裡）
    POST   /api/records        同上，多帶 "key"（瀏覽器的金鑰）就把這批紀錄記在它名下；已經有、還沒主的紀錄也歸它
    POST   /api/records/rename {"key", "from": [名字], "to": 名字}，把這把金鑰名下、角色叫 from 的紀錄改名成 to
                               （辨識讀錯名字時，使用者在網頁上修正），回 {"renamed": 筆數}；造型跟著搬，搬不過去又沒有紀錄的舊造型刪掉。
                               to 已經有別的金鑰（或沒記主）的紀錄就回 409，免得改成別人的名字去改人家的造型、灌人家的排行榜
    POST   /api/key/merge      {"key": 舊金鑰, "into": 新金鑰}，把舊金鑰名下的紀錄與造型搬到新金鑰名下，回 {"moved": 筆數}
                               （使用者把別台電腦、別的瀏覽器的裝置代碼貼過來時，網頁先叫這個再換掉自己的金鑰）
    POST   /api/looks          {"key", "character", "look"}，設那個角色的造型；look 給 null 是拿掉。沒傳過那個角色的紀錄回 403
    POST   /api/looks/mine     {"key"}，回這把金鑰名下的角色與各自目前的造型 {"characters": [{character, look}]}
    GET    /api/leaderboard    ?period=week&limit=50，回三個個人榜（總經驗、最高效率、等級），looks 是榜上有設造型的角色各自的造型
                               period 是 week（這週一起）或 month（這個月 1 號起），照台灣時間；舊的 days=7（最近幾天）照樣能用
    GET    /api/runway         {"characters": [{character, job, level, look}]}，設了造型、而且有算數紀錄的角色（名模伸展台），照名字排；
                               職業是最近一筆讀到的、等級是最高的。名字讀錯時設的造型、紀錄改名後留下的空殼不列
    GET    /api/training       ?period=week&job=法師&level=35&limit=100，回練功榜：地圖 × 職業 × 等級區間的平均效率
    POST   /api/glyphs         {"key"?, "glyphs": [{kind, char, h, w, bits, value, frame, source, version}]}，
                               網頁靠 OCR 學會的字形（楓幣、等級），回 {"accepted": 筆數, "rejected": 筆數}。
                               只收不出：之後直接讀資料檔，整理各台電腦學到的長相、挑出可以放進內建字形的
    POST   /api/snapshots      {"key"?, "kind": "segment"|"anomaly", "uid"?, "reason"?, "version", "state", "crops": {名稱: PNG}}，
                               回 {"code"}。segment 是一段紀錄的快照（uid 是那筆紀錄），anomaly 是辨識一直讀不到東西時拍的
    POST   /api/reports        {"key"?, "version", "note", "state", "log", "crops", "frame": JPEG, "attachments": [JPEG]}，
                               回 {"code", "relayed"}。attachments 是使用者自己附的圖（最多 3 張）；
                               relayed 是有沒有設 Discord（轉發在背景做，失敗只寫 log）
    POST   /api/reports/mine   {"key"}，回 {"reports": [{code, status, at, note, character, mapName, fixedIn, unread, messages}],
                               "unread": 有沒讀東西的回報數}，這把金鑰送的回報，新的在前
    POST   /api/reports/thread {"key", "code"}，回那則回報的描述、狀態、看得到的檔名與整段對話 {messages: [{id, author, body, files, at}]}，
                               順便記成看過了
    POST   /api/reports/reply  {"key", "code", "body", "attachments": [JPEG]}，在自己的回報底下補充（最多 1000 字、3 張圖），回 {"message"}
    POST   /api/reports/file   {"key", "code", "name"}，回那張圖（JPEG）：整張畫面、自己附的圖、對話裡的圖
    GET    /api/notices        {"notices": [{id, title, body, at}]}，目前顯示中的公告，新的在前（最多 NOTICE_PUBLIC 則）
    GET    /api/events         {"at": 抓的時間, "groups": {hair|face|shiny|bright|merchant: {names, period, url, sex?}}}，
                               官網當期機率頁裡的道具名稱（皇家美髮、皇家整形、閃亮彗星、璀璨彗星、神秘商人），每天台灣時間 16:00 後換新；抓不到回 503。
                               髮型、臉型多一個 sex {名稱: [0 男／1 女]}，是官網表格裡那個名字列在 (男) 還是 (女) 那段
    GET    /api/health         {"ok": true, "records": 筆數, "counted": 算進排行榜的筆數}
    GET    /                   轉去網站的排行榜頁籤
    GET    /admin              後臺頁面；以下 /admin/api/ 開頭的除了登入都要先登入（cookie）
    POST   /admin/api/login    {"username", "password"}，對了回 {"ok": true} 並設 cookie
    POST   /admin/api/logout
    GET    /admin/api/records  ?q=&character=&ip=&owner=&status=counted|uncounted&limit=100&offset=0，原始紀錄
    GET    /admin/api/people   ?by=owner|character|ip，依使用者、角色或 IP 彙整
    GET    /admin/api/notices  全部公告（含隱藏的）
    POST   /admin/api/notices  {"title", "body"}，發布一則新公告，回 {"id"}
    POST   /admin/api/notices/<id>         {"title"?, "body"?, "hidden"?}，修改（改內容不會讓看過的人再看一次）
    POST   /admin/api/notices/<id>/delete  刪掉
    GET    /admin/api/unread   {"reports": 有沒看過東西的回報數}
    GET    /admin/api/reports  ?status=sent|working|done，回報列表 {unread, rows}，沒看過的在前
    GET    /admin/api/reports/<代碼>             完整內容（狀態 JSON、描述與 log、所有檔名、對話），順便記成看過了
    GET    /admin/api/reports/<代碼>/files/<檔名> 資料夾裡的一個檔
    POST   /admin/api/reports/<代碼>/status      {"status", "fixedIn"?}，改狀態（處理完畢可以帶修正的版本），對話裡留一則系統訊息
    POST   /admin/api/reports/<代碼>/reply       {"body", "attachments"?}，回覆回報者
    POST   /api/records/delete、DELETE /api/records/<uid>
                               舊版網頁刪紀錄時會叫的；現在不刪了，照樣回 204，舊網頁才不會卡著一直重試
"""

from __future__ import annotations

import argparse
import base64
import binascii
import getpass
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import time
import urllib.request
from html.parser import HTMLParser
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 128 * 1024            # 一次請求的上限；一批 100 筆大約 30 KB
MAX_BATCH = 100
MAX_DB_BYTES = 200 * 1024 * 1024  # 資料檔長到這麼大就不再收，免得把 SD 卡塞滿
MIN_FREE_BYTES = 100 * 1024 * 1024
RATE_LIMIT = 120                  # 每個 IP 每分鐘幾個請求
RATE_WINDOW = 60.0
MIN_ACTIVE_SEC = 600              # 活躍不滿 10 分鐘的紀錄不收：太短的效率不準，打幾隻怪就能衝上榜
BOARD_TTL = 60.0
MAX_LIMIT = 200
LEVEL_BAND = 10                   # 練功榜的等級區間：1–10、11–20…
SITE = "https://andy971029.github.io/PrisonDiary/"
LOOK_PARTS = 24                   # 一套造型最多幾個部位；紙娃娃現在有 12 類時裝
LOOK_PART = re.compile(r"[A-Za-z]{1,24}\Z")
MAX_GLYPHS = 200                  # 一次最多回報幾個字形；一個約 150 位元組
GLYPH_KINDS = ("meso", "level")
GLYPH_MAX_SIDE = 40               # 字形最大邊長；原尺寸的數字是 5x9 上下
GLYPH_VALUE = re.compile(r"[0-9]{1,13}\Z")

NAMES_PATH = Path(__file__).resolve().parent / "names.json"
SNAP_KINDS = ("segment", "anomaly")
MAX_SNAP_BODY = 3 * 1024 * 1024   # 自動快照：原尺寸的小裁切圖，一份通常不到 20 KB；左上角那塊可能上百 KB
MAX_REPORT_BODY = 16 * 1024 * 1024  # 回報帶整張畫面與使用者附的圖（JPEG，base64 後大三分之一）
SNAP_CROPS = 16                   # 一段紀錄的快照有開頭、最後各一組，一組最多 8 塊
SNAP_CROP_BYTES = 128 * 1024      # 一塊裁切圖（PNG，太大的前端改存 JPEG）；web/index.html 的 SNAP_CROP_BYTES
SNAP_NAME = re.compile(r"[a-z][a-z0-9_-]{0,23}\Z")
SNAP_STATE_BYTES = 64 * 1024
REPORT_NOTE = 2000
REPORT_LOG = 30_000
REPORT_FRAME_BYTES = 4 * 1024 * 1024
REPORT_ATTACHMENTS = 3            # 使用者自己附的圖最多幾張；網頁先轉成 JPEG、壓到 1 MB 左右
REPORT_ATTACH_BYTES = 2 * 1024 * 1024
SNAP_DAILY = 300                  # 一個瀏覽器一天最多幾份自動快照
REPORT_DAILY = 30                 # 一個瀏覽器一天最多回報幾次
SNAP_KEEP_MS = 30 * 86_400_000
SNAP_MAX_BYTES = 300 * 1024 * 1024  # 自動快照加起來的上限；回報不算在內，也一律不刪
# 回報的處理狀態：使用者送出時是 sent，之後由開發者在後臺改
REPORT_STATUSES = {"sent": "已送出", "working": "處理中", "done": "處理完畢"}
REPORT_MINE = 100                 # 「我的回報」最多列幾則
MESSAGE_BODY = 1000               # 回報底下一則對話最多幾個字
MESSAGE_IMAGES = 3                # 一則對話最多附幾張圖（網頁跟附圖一樣先轉成 JPEG）
MESSAGE_DAILY = 30                # 一個瀏覽器一天最多補充幾則
MAX_MESSAGE_BODY = 8 * 1024 * 1024  # 一則對話的請求上限：三張 2 MB 的圖 base64 之後
FIXED_IN = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){1,3}\Z")   # 處理完畢時填的修正版本，例如 0.59.5
REPORT_CODE = re.compile(r"[A-HJ-NP-Z2-9]{6}\Z")
# 使用者自己看得到的檔案：整張畫面、自己附的圖、對話裡的圖；狀態、log 與裁切圖只在後臺看
REPORT_USER_FILE = re.compile(r"(frame|attach-[1-9]|m[0-9]{1,9}-[1-9])\.jpg\Z")
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 沒有 0/O、1/I，念給別人聽不會搞混
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
DISCORD_ENV = "PRISONDIARY_DISCORD_WEBHOOK"
DISCORD_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")
UID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
EARLIEST_MS = 1_577_836_800_000   # 2020-01-01，比這更早的時間一定是壞資料
DAY_MS = 86_400_000
TW_OFFSET_MS = 8 * 3_600_000      # 周榜、月榜照台灣時間（UTC+8，沒有日光節約）切
PERIODS = ("week", "month")
MAX_SEC = 30 * 86_400             # 一段紀錄不可能超過 30 天
MAX_EXP = 10 ** 13
# 每小時經驗超過這個量的紀錄不算排行榜：一定是經驗值讀錯位數（2026-11 有一筆每小時 44 億）。
# 目前真的最高大約每小時 170 萬，經典版高等級也遠不到這個數，留很大的餘裕。
MAX_RATE_PER_HOUR = 30_000_000

ADMIN_COOKIE = "pd_admin"
ADMIN_SESSION_SEC = 12 * 3600     # 登入一次能用多久
ADMIN_MAX_SESSIONS = 20
ADMIN_FAIL_LIMIT = 5              # 同一個 IP 在 ADMIN_FAIL_WINDOW 內登入失敗幾次就鎖住
ADMIN_FAIL_WINDOW = 15 * 60
ADMIN_MAX_BODY = 16 * 1024       # 登入與公告；公告內文最多 NOTICE_BODY 個字
NOTICE_TITLE = 60
NOTICE_BODY = 2000
NOTICE_PUBLIC = 20
ADMIN_PAGE_LIMIT = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    uid         TEXT PRIMARY KEY,
    character   TEXT NOT NULL,
    job         TEXT NOT NULL,
    level       INTEGER,
    map_id      TEXT NOT NULL,
    map_name    TEXT NOT NULL,
    start_at    INTEGER NOT NULL,
    end_at      INTEGER NOT NULL,
    cum_net     INTEGER NOT NULL,
    active_sec  REAL NOT NULL,
    idle_sec    REAL NOT NULL,
    ip          TEXT NOT NULL,
    received_at INTEGER NOT NULL,
    owner       TEXT,
    status      TEXT NOT NULL DEFAULT '',  -- 空字串是算進排行榜；不然是不算的原因（見 status_of）
    boost15_sec REAL,                      -- 活躍時間裡開著 1.5 倍經驗券的秒數；v0.55.0 以前的紀錄沒有（NULL）
    boost2_sec  REAL,                      -- 同上，2 倍經驗券
    prayer_sec  REAL                       -- 活躍時間裡開著神聖祈禱的秒數；v0.56.0 以前的紀錄沒有（NULL）
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS records_character ON records (character, end_at);
CREATE INDEX IF NOT EXISTS records_end ON records (end_at);
CREATE TABLE IF NOT EXISTS glyphs (
    kind        TEXT NOT NULL,
    char        TEXT NOT NULL,
    h           INTEGER NOT NULL,
    w           INTEGER NOT NULL,
    bits        TEXT NOT NULL,
    reporter    TEXT NOT NULL,     -- 瀏覽器金鑰的雜湊；沒帶金鑰的是 "ip:" 加 IP。同一台回報同一個字形只記一次
    value       TEXT NOT NULL,     -- 學到它的時候 OCR 讀出來的整個數字
    frame_w     INTEGER NOT NULL,  -- 辨識用的畫面大小（遊戲被放大顯示時是縮回去的大小）
    frame_h     INTEGER NOT NULL,
    source_w    INTEGER NOT NULL,  -- 分享進來的原始畫面大小
    source_h    INTEGER NOT NULL,
    version     TEXT NOT NULL,
    ip          TEXT NOT NULL,
    received_at INTEGER NOT NULL,
    PRIMARY KEY (kind, char, h, w, bits, reporter)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS snapshots (
    code        TEXT PRIMARY KEY,  -- 六個字的代碼，也是 snapshots/ 底下的資料夾名稱
    kind        TEXT NOT NULL,     -- segment、anomaly 或 report
    uid         TEXT,              -- segment：那段紀錄的 uid（讀不到角色名字的紀錄沒有）
    reason      TEXT NOT NULL DEFAULT '',  -- anomaly：讀不到什麼；segment：沒有 uid 的原因
    note        TEXT NOT NULL DEFAULT '',  -- report：使用者寫的描述
    character   TEXT NOT NULL DEFAULT '',
    version     TEXT NOT NULL,
    reporter    TEXT NOT NULL,     -- 瀏覽器金鑰的雜湊；沒帶金鑰的是 "ip:" 加 IP
    ip          TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    bytes       INTEGER NOT NULL,  -- 資料夾裡的檔案加起來多大
    files       TEXT NOT NULL      -- 資料夾裡的檔名，逗號分隔
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS snapshots_uid ON snapshots (uid);
CREATE INDEX IF NOT EXISTS snapshots_created ON snapshots (created_at);
CREATE TABLE IF NOT EXISTS report_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,   -- 只增不減：已讀記的是「看到第幾則」
    code       TEXT NOT NULL,                       -- 哪一則回報（snapshots.code）
    author     TEXT NOT NULL,                       -- user（回報者）、dev（開發者）或 system（狀態變更）
    body       TEXT NOT NULL,
    files      TEXT NOT NULL DEFAULT '',            -- 附的圖，存在 snapshots/<代碼>/m<id>-<n>.jpg，逗號分隔
    ip         TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS report_messages_code ON report_messages (code, id);
CREATE TABLE IF NOT EXISTS looks (
    character  TEXT PRIMARY KEY,
    look       TEXT NOT NULL,
    owner      TEXT NOT NULL,
    ip         TEXT NOT NULL,
    updated_at INTEGER NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS admin (
    id              INTEGER PRIMARY KEY CHECK (id = 1),   -- 只有一組帳號
    username        TEXT NOT NULL,                        -- 明文
    password_sha256 TEXT NOT NULL,                        -- 密碼的 SHA-256（十六進位）
    updated_at      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS notices (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,   -- 只增不減：網頁記「看過的最大 id」，刪掉的號碼不會再被用到
    title      TEXT NOT NULL,
    body       TEXT NOT NULL,
    hidden     INTEGER NOT NULL DEFAULT 0,          -- 1 是先收起來，不給網頁
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
"""


class Invalid(ValueError):
    """上傳的紀錄不合格；訊息會回給網頁。"""


def _text(raw: dict, key: str, limit: int, *, required: bool = False, multiline: bool = False) -> str:
    value = raw.get(key)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise Invalid(f"{key} 不是文字")
    value = value.strip()
    allowed = "\n\t" if multiline else ""
    if len(value) > limit or any((ord(ch) < 32 and ch not in allowed) or ord(ch) == 127 for ch in value):
        raise Invalid(f"{key} 太長或有控制字元")
    if required and not value:
        raise Invalid(f"{key} 是空的")
    return value


RENAME_MAX = 20     # 一次改名最多幾個舊名字


def validate_notice(raw: object, *, partial: bool = False) -> dict:
    """後臺送來的公告。partial 是修改：沒給的欄位不動。"""
    if not isinstance(raw, dict):
        raise Invalid("要是 JSON 物件")
    out: dict = {}
    for key, limit, multiline in (("title", NOTICE_TITLE, False), ("body", NOTICE_BODY, True)):
        if partial and key not in raw:
            continue
        out[key] = _text(raw, key, limit, required=True, multiline=multiline)
    if "hidden" in raw:
        if not isinstance(raw["hidden"], bool):
            raise Invalid("hidden 要是 true 或 false")
        out["hidden"] = int(raw["hidden"])
    if partial and not out:
        raise Invalid("沒有要改的欄位")
    return out


def validate_rename(raw: dict) -> tuple[list[str], str]:
    """改名請求：from 是 1 到 RENAME_MAX 個舊名字，to 是新名字（跟紀錄的 character 同一套規則）。"""
    target = _text(raw, "to", 24, required=True)
    sources = raw.get("from")
    if not isinstance(sources, list) or not 0 < len(sources) <= RENAME_MAX:
        raise Invalid(f"from 要是 1 到 {RENAME_MAX} 個名字")
    names = []
    for i, _ in enumerate(sources):
        name = _text({"from": sources[i]}, "from", 24, required=True)
        if name != target and name not in names:
            names.append(name)
    if not names:
        raise Invalid("from 跟 to 一樣")
    return names, target


def _number(raw: dict, key: str, low: float, high: float) -> float:
    value = raw.get(key)
    # bool 在 Python 裡也是 int，true 不該被當成 1
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Invalid(f"{key} 不是數字")
    if not low <= value <= high:
        raise Invalid(f"{key} 超出範圍")
    return value


def validate(raw: object, now_ms: int) -> dict:
    """把網頁的一筆紀錄（camelCase）檢查過，轉成資料表的欄位；不合格丟 Invalid。"""
    if not isinstance(raw, dict):
        raise Invalid("不是物件")
    uid = raw.get("uid")
    if not isinstance(uid, str) or not UID.match(uid):
        raise Invalid("uid 格式不對")
    level = raw.get("level")
    if level is not None:
        level = _number(raw, "level", 1, 300)
        if level != int(level):
            raise Invalid("level 不是整數")
        level = int(level)
    # 使用者的時鐘可能快一點，放寬一天
    start_at = int(_number(raw, "startAt", EARLIEST_MS, now_ms + DAY_MS))
    end_at = int(_number(raw, "endAt", start_at, now_ms + DAY_MS))
    cum_net = round(_number(raw, "cumNet", 0, MAX_EXP))
    if cum_net <= 0:
        raise Invalid("cumNet 不是正數")
    active_sec = float(_number(raw, "activeSec", 0, MAX_SEC))
    if active_sec < MIN_ACTIVE_SEC:
        raise Invalid("活躍時間不滿 10 分鐘")
    return {
        "uid": uid,
        "character": _text(raw, "character", 24, required=True),
        "job": _text(raw, "job", 24),
        "level": level,
        "map_id": _text(raw, "mapId", 128),
        "map_name": _text(raw, "mapName", 48),
        "start_at": start_at,
        "end_at": end_at,
        "cum_net": cum_net,
        "active_sec": active_sec,
        "idle_sec": float(_number(raw, "idleSec", 0, MAX_SEC)),
        "boost15_sec": _boost(raw, "boost15Sec", active_sec),
        "boost2_sec": _boost(raw, "boost2Sec", active_sec),
        "prayer_sec": _boost(raw, "prayerSec", active_sec),
    }


def _boost(raw: dict, key: str, active_sec: float) -> float | None:
    """加倍券、神聖祈禱開了幾秒（算在活躍時間裡）。舊版網頁沒有這一欄，是 None；超過活躍時間的截到活躍時間。"""
    if raw.get(key) is None:
        return None
    return min(float(_number(raw, key, 0, MAX_SEC)), active_sec)


def _round(value: float | None) -> int | None:
    return None if value is None else round(value)


def window_start(now_ms: int, period: str | None = None, days: int | None = None) -> int:
    """排行榜只算結束時間在這之後的紀錄（毫秒）。period 是自然週、自然月，照台灣時間切：
    week 從這週一 00:00 起、month 從這個月 1 號 00:00 起；沒給 period 就看 days（最近幾天），都沒給是全部。"""
    if period in PERIODS:
        day = (now_ms + TW_OFFSET_MS) // DAY_MS               # 台灣時間的第幾天（1970-01-01 是第 0 天，星期四）
        if period == "week":
            start = day - (day + 3) % 7                         # 往回退到星期一
        else:
            d = time.gmtime(day * 86_400)
            start = day - (d.tm_mday - 1)                       # 往回退到 1 號
        return start * DAY_MS - TW_OFFSET_MS
    return now_ms - days * DAY_MS if days else 0


class Names:
    """後端認得的職業與地圖名稱（names.json）。"""

    def __init__(self, jobs, maps, no_board_maps=()) -> None:
        self.jobs = frozenset(jobs)
        self.maps = frozenset(maps)
        self.no_board_maps = frozenset(no_board_maps)

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Names":
        path = NAMES_PATH if path is None else Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        names = cls(data["jobs"], data["maps"], data.get("noBoardMaps", ()))
        if not names.jobs or not names.maps:
            raise ValueError(f"{path} 的職業或地圖清單是空的")
        return names


def status_of(row: dict, names: Names) -> str:
    """一筆紀錄算不算排行榜：算就回空字串，不算回原因。角色名字、10 分鐘在 validate 就擋掉了。"""
    if row["level"] is None:
        return "沒有等級"
    if not row["job"]:
        return "沒有職業"
    if row["job"] not in names.jobs:
        return "職業不在清單裡"
    if not row["map_name"]:
        return "沒有地圖名稱"
    if row["map_name"] not in names.maps:
        return "地圖不在清單裡"
    if row["map_name"] in names.no_board_maps:
        return "女神組隊任務的地圖"
    if row["active_sec"] > 0 and row["cum_net"] * 3600 / row["active_sec"] > MAX_RATE_PER_HOUR:
        return "效率不合理（經驗值疑似讀錯）"
    return ""


def _look_int(value: object, name: str, high: int, *, optional: bool = False) -> int | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
        raise Invalid(f"造型的 {name} 不對")
    return value


def validate_look(raw: object) -> dict:
    """檢查網頁傳來的一套造型，只留認得的欄位。

    造型是紙娃娃的零件編號：膚色、髮型、臉型、各自的混色、每個部位穿哪一件、武器類型。
    這裡只擋格式；編號存不存在由網頁畫的時候處理（下一版客戶端拿掉的零件，網頁會當作沒穿）。
    """
    if not isinstance(raw, dict):
        raise Invalid("造型不是物件")
    mix = raw.get("mix") if raw.get("mix") is not None else {}
    worn = raw.get("worn") if raw.get("worn") is not None else {}
    if not isinstance(mix, dict) or not isinstance(worn, dict) or len(worn) > LOOK_PARTS:
        raise Invalid("造型的 mix 或 worn 不對")
    for part in worn:
        if not isinstance(part, str) or not LOOK_PART.match(part):
            raise Invalid("造型的部位名稱不對")
    return {
        "skin": _look_int(raw.get("skin"), "skin", 999),
        "hair": _look_int(raw.get("hair"), "hair", 9_999_999),
        "face": _look_int(raw.get("face"), "face", 9_999_999),
        "mix": {kind: _look_int(mix.get(kind), "mix", 99, optional=True) for kind in ("hair", "face")},
        "worn": {part: _look_int(worn[part], part, 99_999_999) for part in sorted(worn)},
        "group": _look_int(raw.get("group"), "group", 999, optional=True),
    }


def _size(raw: dict, key: str) -> tuple[int, int]:
    value = raw.get(key)
    if (not isinstance(value, list) or len(value) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) and 0 < v <= 10000 for v in value)):
        raise Invalid(f"{key} 要是 [寬, 高]")
    return value[0], value[1]


def validate_glyph(raw: object) -> dict:
    """網頁回報的一個字形，檢查過轉成資料表的欄位；不合格丟 Invalid。"""
    if not isinstance(raw, dict):
        raise Invalid("不是物件")
    kind = raw.get("kind")
    if kind not in GLYPH_KINDS:
        raise Invalid("kind 不對")
    char = raw.get("char")
    if not isinstance(char, str) or len(char) != 1 or not char.isdigit() or not char.isascii():
        raise Invalid("char 要是一個數字")
    h = int(_number(raw, "h", 1, GLYPH_MAX_SIDE))
    w = int(_number(raw, "w", 1, GLYPH_MAX_SIDE))
    if raw["h"] != h or raw["w"] != w:
        raise Invalid("h、w 要是整數")
    bits = raw.get("bits")
    try:
        packed = base64.b64decode(bits, validate=True) if isinstance(bits, str) else None
    except (ValueError, binascii.Error):
        packed = None
    if packed is None or len(packed) != (h * w + 7) // 8:
        raise Invalid("bits 跟 h、w 對不上")
    value = raw.get("value")
    if not isinstance(value, str) or not GLYPH_VALUE.match(value) or char not in value:
        raise Invalid("value 不對")
    frame_w, frame_h = _size(raw, "frame")
    source_w, source_h = _size(raw, "source")
    return {
        "kind": kind, "char": char, "h": h, "w": w, "bits": bits, "value": value,
        "frame_w": frame_w, "frame_h": frame_h, "source_w": source_w, "source_h": source_h,
        "version": _text(raw, "version", 20),
    }


def crop_ext(data: bytes) -> str:
    """裁切圖的副檔名：PNG 或 JPEG。"""
    return "jpg" if data.startswith(JPEG_MAGIC) else "png"


def _blob(value: object, magic: bytes | tuple[bytes, ...], limit: int, name: str) -> bytes:
    """base64（可以帶 data: 開頭）解成位元組，檢查檔頭與大小。"""
    if not isinstance(value, str) or len(value) > limit * 4 // 3 + 64:
        raise Invalid(f"{name} 不是文字或太大")
    if value.startswith("data:"):
        value = value.partition(",")[2]
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise Invalid(f"{name} 不是 base64") from None
    if not data.startswith(magic) or len(data) > limit:
        raise Invalid(f"{name} 格式不對或太大")
    return data


def _state_json(value: object) -> str:
    if not isinstance(value, dict):
        raise Invalid("state 要是物件")
    text = json.dumps(value, ensure_ascii=False, indent=1)
    if len(text.encode("utf-8")) > SNAP_STATE_BYTES:
        raise Invalid("state 太大")
    return text


def validate_snapshot(raw: object, *, report: bool = False) -> dict:
    """自動快照或問題回報，檢查過轉成要存的內容；不合格丟 Invalid。"""
    if not isinstance(raw, dict):
        raise Invalid("不是物件")
    out = {
        "kind": "report",
        "uid": None,
        "reason": "",
        "note": "",
        "version": _text(raw, "version", 24, required=True),
        "state": _state_json(raw.get("state")),
        "log": "",
        "frame": None,
        "attachments": [],
    }
    state = raw["state"]
    character = state.get("character")
    out["character"] = character.strip()[:24] if isinstance(character, str) else ""
    map_name = state.get("mapName")
    out["map_name"] = map_name.strip()[:60] if isinstance(map_name, str) else ""
    if report:
        out["note"] = _text(raw, "note", REPORT_NOTE, multiline=True)
        out["log"] = _text(raw, "log", REPORT_LOG, multiline=True)
        if raw.get("frame") is not None:
            out["frame"] = _blob(raw["frame"], JPEG_MAGIC, REPORT_FRAME_BYTES, "frame")
        attachments = raw.get("attachments") if raw.get("attachments") is not None else []
        if not isinstance(attachments, list) or len(attachments) > REPORT_ATTACHMENTS:
            raise Invalid(f"attachments 要是最多 {REPORT_ATTACHMENTS} 張的陣列")
        out["attachments"] = [_blob(value, JPEG_MAGIC, REPORT_ATTACH_BYTES, f"attachments[{i}]")
                              for i, value in enumerate(attachments)]
    else:
        kind = raw.get("kind")
        if kind not in SNAP_KINDS:
            raise Invalid("kind 不對")
        out["kind"] = kind
        uid = raw.get("uid")
        if uid is not None and (not isinstance(uid, str) or not UID.match(uid)):
            raise Invalid("uid 格式不對")
        out["uid"] = uid
        out["reason"] = _text(raw, "reason", 48)
        if kind == "anomaly" and not out["reason"]:
            raise Invalid("anomaly 要有 reason")
    crops = raw.get("crops") if raw.get("crops") is not None else {}
    if not isinstance(crops, dict) or len(crops) > SNAP_CROPS:
        raise Invalid(f"crops 要是最多 {SNAP_CROPS} 塊的物件")
    out["crops"] = {}
    for name, value in crops.items():
        if not isinstance(name, str) or not SNAP_NAME.match(name):
            raise Invalid("crops 的名稱不對")
        out["crops"][name] = _blob(value, (PNG_MAGIC, JPEG_MAGIC), SNAP_CROP_BYTES, f"crops.{name}")
    return out


def validate_message(raw: object) -> tuple[str, list[bytes]]:
    """回報底下的一則對話：(內文, JPEG 圖)。內文與圖至少要有一樣；不合格丟 Invalid。"""
    if not isinstance(raw, dict):
        raise Invalid("內容要是一個物件")
    body = _text(raw, "body", MESSAGE_BODY, multiline=True).strip()
    images = raw.get("attachments") if raw.get("attachments") is not None else []
    if not isinstance(images, list) or len(images) > MESSAGE_IMAGES:
        raise Invalid(f"attachments 要是最多 {MESSAGE_IMAGES} 張的陣列")
    blobs = [_blob(value, JPEG_MAGIC, REPORT_ATTACH_BYTES, f"attachments[{i}]") for i, value in enumerate(images)]
    if not body and not blobs:
        raise Invalid("要寫點什麼或附一張圖")
    return body, blobs


def new_code() -> str:
    return "".join(secrets.choice(CODE_CHARS) for _ in range(6))


def owner_of(key: object) -> str | None:
    """瀏覽器金鑰的雜湊，資料表裡存的是它；金鑰格式不對回 None。"""
    if not isinstance(key, str) or not UID.match(key):
        return None
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def hash_password(password: str) -> str:
    """後臺密碼存的樣子：UTF-8 的 SHA-256，十六進位。"""
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


class AdminSessions:
    """後臺的登入狀態與登入失敗次數，只放在記憶體。cookie 裡是隨機的 token，這裡只存它的雜湊。"""

    def __init__(self, ttl: float = ADMIN_SESSION_SEC, fail_limit: int = ADMIN_FAIL_LIMIT,
                 fail_window: float = ADMIN_FAIL_WINDOW) -> None:
        self.ttl = ttl
        self.fail_limit = fail_limit
        self.fail_window = fail_window
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}
        self._fails: dict[str, list[float]] = {}

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def locked(self, ip: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            recent = [t for t in self._fails.get(ip, []) if now - t < self.fail_window]
            if recent:
                self._fails[ip] = recent
            else:
                self._fails.pop(ip, None)
            return len(recent) >= self.fail_limit

    def fail(self, ip: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._fails) > 10_000:
                self._fails.clear()
            self._fails.setdefault(ip, []).append(now)

    def open(self, now: float | None = None) -> str:
        now = time.monotonic() if now is None else now
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions = {k: v for k, v in self._sessions.items() if v > now}
            while len(self._sessions) >= ADMIN_MAX_SESSIONS:
                self._sessions.pop(min(self._sessions, key=self._sessions.get))
            self._sessions[self._digest(token)] = now + self.ttl
        return token

    def valid(self, token: str | None, now: float | None = None) -> bool:
        if not token:
            return False
        now = time.monotonic() if now is None else now
        with self._lock:
            expires = self._sessions.get(self._digest(token))
            return expires is not None and expires > now

    def close(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._sessions.pop(self._digest(token), None)


class Full(RuntimeError):
    """資料檔或磁碟滿了，不再收新紀錄。"""


class Busy(RuntimeError):
    """同一個瀏覽器今天傳太多快照或回報了。"""


class Taken(RuntimeError):
    """改名的新名字已經是別人的角色。"""


class Store:
    """SQLite 的包裝。只有一條連線，所有讀寫排隊（量很小，不需要連線池）。"""

    def __init__(self, path: str | Path, *, names: Names | None = None, snap_dir: str | Path | None = None,
                 max_bytes: int = MAX_DB_BYTES, min_free: int = MIN_FREE_BYTES,
                 snap_max_bytes: int = SNAP_MAX_BYTES) -> None:
        self.path = str(path)
        self.names = names or Names.load()
        # 快照的圖片放在資料檔旁邊；記憶體裡的資料庫（測試）要另外給資料夾，沒給就不收快照
        if snap_dir is None and self.path != ":memory:":
            snap_dir = Path(self.path).parent / "snapshots"
        self.snap_dir = Path(snap_dir) if snap_dir is not None else None
        if self.snap_dir is not None:
            self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.snap_max_bytes = snap_max_bytes
        self.max_bytes = max_bytes
        self.min_free = min_free
        self._lock = threading.Lock()
        self._boards: dict[tuple, tuple[float, dict]] = {}
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        if self.path != ":memory:":
            # WAL + NORMAL：每次寫入少同步幾次磁碟，對 SD 卡比較溫和；斷電最多丟最後幾筆，不會壞檔
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        # owner 欄是後來才加的：舊的資料檔補上這一欄（值是空的，等那個瀏覽器下次開頁重傳時認領）
        if "owner" not in {row[1] for row in self._db.execute("PRAGMA table_info(records)")}:
            self._db.execute("ALTER TABLE records ADD COLUMN owner TEXT")
        self._db.execute("CREATE INDEX IF NOT EXISTS records_owner ON records (owner, character)")
        # status 欄也是後來才加的；不管新舊，每次啟動都照目前的名稱清單重算一次
        if "status" not in {row[1] for row in self._db.execute("PRAGMA table_info(records)")}:
            self._db.execute("ALTER TABLE records ADD COLUMN status TEXT NOT NULL DEFAULT ''")
        # 加倍券時間（v0.55.0）、祈禱時間（v0.56.0）也是後來才加的；舊紀錄留 NULL，代表「不知道」，不是沒開
        for column in ("boost15_sec", "boost2_sec", "prayer_sec"):
            if column not in {row[1] for row in self._db.execute("PRAGMA table_info(records)")}:
                self._db.execute(f"ALTER TABLE records ADD COLUMN {column} REAL")
        self._restatus()
        self._migrate_reports()
        # 門檻是後來才加的：之前收下的短紀錄在啟動時清掉
        self._db.execute("DELETE FROM records WHERE active_sec < ?", (MIN_ACTIVE_SEC,))
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _migrate_reports(self) -> None:
        """回報的處理狀態與已讀是後來才加的欄位：舊的資料檔補上，舊回報算「已送出」、開發者看過了。

        user_seen 與 admin_seen 記的是「看到第幾則對話」（report_messages.id）；admin_seen 是 -1
        代表開發者還沒打開過這則回報（新回報）。地圖名稱原本只在 state.json 裡，補欄位時讀出來。
        """
        have = {row[1] for row in self._db.execute("PRAGMA table_info(snapshots)")}
        for column, ddl in (("status", "TEXT NOT NULL DEFAULT ''"), ("fixed_in", "TEXT NOT NULL DEFAULT ''"),
                            ("map_name", "TEXT"), ("user_seen", "INTEGER NOT NULL DEFAULT 0"),
                            ("admin_seen", "INTEGER NOT NULL DEFAULT 0")):
            if column not in have:
                self._db.execute(f"ALTER TABLE snapshots ADD COLUMN {column} {ddl}")
        self._db.execute("UPDATE snapshots SET status = 'sent' WHERE kind = 'report' AND status = ''")
        missing = self._db.execute("SELECT code FROM snapshots WHERE kind = 'report' AND map_name IS NULL").fetchall()
        for (code,) in missing:
            name = ""
            if self.snap_dir is not None:
                try:
                    state = json.loads((self.snap_dir / code / "state.json").read_text(encoding="utf-8"))
                    name = state.get("mapName") if isinstance(state.get("mapName"), str) else ""
                except (OSError, ValueError, AttributeError):
                    pass
            self._db.execute("UPDATE snapshots SET map_name = ? WHERE code = ?", ((name or "").strip()[:60], code))
        self._db.execute("CREATE INDEX IF NOT EXISTS snapshots_reporter ON snapshots (reporter, kind, created_at)")

    def _restatus(self) -> None:
        cur = self._db.execute("SELECT uid, level, job, map_name, cum_net, active_sec, status FROM records")
        cols = [d[0] for d in cur.description]
        changes = []
        for values in cur.fetchall():
            row = dict(zip(cols, values))
            status = status_of(row, self.names)
            if status != row["status"]:
                changes.append((status, row["uid"]))
        self._db.executemany("UPDATE records SET status = ? WHERE uid = ?", changes)

    def _check_room(self) -> None:
        if self.path == ":memory:":
            return
        target = Path(self.path)
        if target.stat().st_size > self.max_bytes:
            raise Full("資料檔已達上限")
        if shutil.disk_usage(target.parent).free < self.min_free:
            raise Full("磁碟空間不足")

    def add(self, raws: list, ip: str, now_ms: int | None = None, *,
            owner: str | None = None) -> tuple[list[str], list[dict], list[dict]]:
        """存一批紀錄。回 (收下的 uid, 被拒絕的 {uid, reason}, 收下但不算排行榜的 {uid, reason})；已經有的 uid 也算收下。

        owner 是上傳的瀏覽器（金鑰的雜湊）。已經有、但還沒記主的紀錄（這個功能上線前收的）也歸它；
        已經有主的不改，先傳的人是主。
        """
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        accepted: list[str] = []
        rejected: list[dict] = []
        uncounted: list[dict] = []
        rows: list[dict] = []
        for raw in raws:
            try:
                row = validate(raw, now_ms)
            except Invalid as err:
                uid = raw.get("uid") if isinstance(raw, dict) else None
                rejected.append({"uid": uid if isinstance(uid, str) else None, "reason": str(err)})
                continue
            row["ip"] = ip
            row["received_at"] = now_ms
            row["owner"] = owner
            row["status"] = status_of(row, self.names)
            rows.append(row)
            accepted.append(row["uid"])
            if row["status"]:
                uncounted.append({"uid": row["uid"], "reason": row["status"]})
        if rows:
            with self._lock:
                self._check_room()
                self._db.executemany(
                    "INSERT INTO records (uid, character, job, level, map_id, map_name, start_at, end_at,"
                    " cum_net, active_sec, idle_sec, ip, received_at, owner, status, boost15_sec, boost2_sec, prayer_sec)"
                    " VALUES (:uid, :character, :job, :level, :map_id, :map_name, :start_at, :end_at,"
                    " :cum_net, :active_sec, :idle_sec, :ip, :received_at, :owner, :status, :boost15_sec, :boost2_sec, :prayer_sec)"
                    " ON CONFLICT (uid) DO NOTHING",
                    rows,
                )
                if owner:
                    self._db.executemany(
                        "UPDATE records SET owner = ? WHERE uid = ? AND owner IS NULL",
                        [(owner, row["uid"]) for row in rows],
                    )
                self._db.commit()
                self._boards.clear()
        return accepted, rejected, uncounted

    def add_glyphs(self, raws: list, ip: str, now_ms: int | None = None, *,
                   owner: str | None = None) -> tuple[int, int]:
        """存一批回報的字形。回 (收下幾個, 不合格幾個)；同一台已經回報過的同一個字形也算收下。"""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        rows = []
        rejected = 0
        for raw in raws:
            try:
                row = validate_glyph(raw)
            except Invalid:
                rejected += 1
                continue
            row.update(reporter=owner or f"ip:{ip}", ip=ip, received_at=now_ms)
            rows.append(row)
        if rows:
            with self._lock:
                self._check_room()
                self._db.executemany(
                    "INSERT INTO glyphs (kind, char, h, w, bits, reporter, value, frame_w, frame_h,"
                    " source_w, source_h, version, ip, received_at)"
                    " VALUES (:kind, :char, :h, :w, :bits, :reporter, :value, :frame_w, :frame_h,"
                    " :source_w, :source_h, :version, :ip, :received_at)"
                    " ON CONFLICT DO NOTHING",
                    rows,
                )
                self._db.commit()
        return len(rows), rejected

    def rename(self, owner: str, sources: list[str], target: str) -> int:
        """這把金鑰名下、角色叫 sources 其中之一的紀錄改名成 target，回改了幾筆。

        辨識把名字讀錯時（罕用字、多讀一個標點），使用者在網頁上修正，傳過的紀錄跟著改；
        只動自己名下的，別人傳的同名紀錄不碰。舊名字的造型是這把金鑰設的、新名字還沒有造型，就一起搬過去；
        新名字已經有造型（或舊名字不只一個有造型）時，搬不過去的舊造型刪掉，免得留在一個沒有紀錄的名字上
        （實例：o婗婗o 讀成 o盡刀o 時替 o盡刀o 設了造型，紀錄改回來後那套造型就成了空殼）。
        舊名字還有別人傳的紀錄時，那個角色還在，造型留著。
        新名字已經有別的金鑰（或還沒記主）的紀錄就丟 Taken、什麼都不改：不然改成別人的名字，
        就能拿到那個角色的造型權限，經驗也會算進人家的排行榜。
        """
        marks = ",".join("?" * len(sources))
        with self._lock:
            if self._db.execute(
                    "SELECT 1 FROM records WHERE character = ? AND (owner IS NULL OR owner != ?) LIMIT 1",
                    (target, owner)).fetchone():
                raise Taken(f"排行榜上已經有別人的「{target}」，不能改成這個名字")
            n = self._db.execute(
                f"UPDATE records SET character = ? WHERE owner = ? AND character IN ({marks})",
                (target, owner, *sources)).rowcount
            if n:
                self._db.execute(
                    f"UPDATE OR IGNORE looks SET character = ? WHERE owner = ? AND character IN ({marks})"
                    " AND NOT EXISTS (SELECT 1 FROM looks WHERE character = ?)",
                    (target, owner, *sources, target))
                self._db.execute(
                    f"DELETE FROM looks WHERE owner = ? AND character IN ({marks})"
                    " AND NOT EXISTS (SELECT 1 FROM records r WHERE r.character = looks.character)",
                    (owner, *sources))
                self._boards.clear()
            self._db.commit()
        return n

    def merge_owner(self, old: str, new: str) -> int:
        """舊金鑰名下的紀錄與造型都改記在新金鑰名下，回搬了幾筆紀錄。兩把都知道才叫得到，等於證明是同一個人。"""
        with self._lock:
            n = self._db.execute("UPDATE records SET owner = ? WHERE owner = ?", (new, old)).rowcount
            self._db.execute("UPDATE looks SET owner = ? WHERE owner = ?", (new, old))
            self._db.commit()
        return n

    def set_look(self, owner: str, character: str, look: dict | None, ip: str, now_ms: int | None = None) -> bool:
        """設（look 是 None 就拿掉）一個角色的造型。這把金鑰沒傳過那個角色的紀錄就不動，回 False。"""
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with self._lock:
            mine = self._db.execute(
                "SELECT 1 FROM records WHERE owner = ? AND character = ? LIMIT 1", (owner, character)).fetchone()
            if not mine:
                return False
            if look is None:
                self._db.execute("DELETE FROM looks WHERE character = ?", (character,))
            else:
                self._check_room()
                self._db.execute(
                    "INSERT INTO looks (character, look, owner, ip, updated_at) VALUES (?, ?, ?, ?, ?)"
                    " ON CONFLICT (character) DO UPDATE SET look = excluded.look, owner = excluded.owner,"
                    " ip = excluded.ip, updated_at = excluded.updated_at",
                    (character, json.dumps(look, separators=(",", ":")), owner, ip, now_ms),
                )
            self._db.commit()
            self._boards.clear()
        return True

    def my_looks(self, owner: str) -> list[dict]:
        """這把金鑰名下的角色（傳過紀錄的），以及各自目前的造型（沒設是 None；可能是別台電腦設的）。"""
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT r.character, l.look FROM records r LEFT JOIN looks l ON l.character = r.character"
                " WHERE r.owner = ? ORDER BY r.character", (owner,)).fetchall()
        return [{"character": c, "look": json.loads(look) if look else None} for c, look in rows]

    def add_snapshot(self, snap: dict, reporter: str, ip: str, now_ms: int | None = None) -> str:
        """存一份快照或回報，回代碼。圖片寫進 snapshots/<代碼>/，資料表只記索引；順便清掉過期的。"""
        if self.snap_dir is None:
            raise Full("沒有放快照的地方")
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        files = {"state.json": snap["state"].encode("utf-8")}
        if snap["note"] or snap["log"]:
            files["report.txt"] = f"{snap['note']}\n\n----- log -----\n{snap['log']}\n".encode("utf-8")
        if snap["frame"]:
            files["frame.jpg"] = snap["frame"]
        for i, data in enumerate(snap["attachments"], 1):
            files[f"attach-{i}.jpg"] = data
        for name, data in snap["crops"].items():
            files[f"{name}.{crop_ext(data)}"] = data
        size = sum(len(data) for data in files.values())
        report = snap["kind"] == "report"
        with self._lock:
            self._check_room()
            if shutil.disk_usage(self.snap_dir).free < self.min_free:
                raise Full("磁碟空間不足")
            daily = self._db.execute(
                "SELECT COUNT(*) FROM snapshots WHERE reporter = ? AND created_at > ? AND (kind = 'report') = ?",
                (reporter, now_ms - DAY_MS, report),
            ).fetchone()[0]
            if daily >= (REPORT_DAILY if report else SNAP_DAILY):
                raise Busy("今天傳的已經夠多了，明天再來")
            code = new_code()
            while self._db.execute("SELECT 1 FROM snapshots WHERE code = ?", (code,)).fetchone():
                code = new_code()
            folder = self.snap_dir / code
            folder.mkdir(parents=True)
            for name, data in files.items():
                (folder / name).write_bytes(data)
            self._db.execute(
                "INSERT INTO snapshots (code, kind, uid, reason, note, character, version, reporter, ip, created_at, bytes, files,"
                " status, map_name, admin_seen)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (code, snap["kind"], snap["uid"], snap["reason"], snap["note"], snap["character"], snap["version"],
                 reporter, ip, now_ms, size, ",".join(files),
                 "sent" if report else "", snap.get("map_name", ""), -1 if report else 0),
            )
            self._db.commit()
            self._prune(now_ms)
        return code

    def _prune(self, now_ms: int) -> None:
        """自動快照留 30 天，加起來超過上限就從最舊的刪。回報（連同底下的對話與圖）一律不刪。呼叫前要拿著鎖。"""
        old = self._db.execute(
            "SELECT code FROM snapshots WHERE kind <> 'report' AND created_at < ?", (now_ms - SNAP_KEEP_MS,),
        ).fetchall()
        doomed = [code for (code,) in old]
        total = self._db.execute("SELECT COALESCE(SUM(bytes), 0) FROM snapshots WHERE kind <> 'report'").fetchone()[0]
        total -= sum(self._db.execute("SELECT bytes FROM snapshots WHERE code = ?", (c,)).fetchone()[0] for c in doomed)
        if total > self.snap_max_bytes:
            rest = self._db.execute(
                "SELECT code, bytes FROM snapshots WHERE kind <> 'report' ORDER BY created_at"
            ).fetchall()
            for code, size in rest:
                if total <= self.snap_max_bytes:
                    break
                if code in doomed:
                    continue
                doomed.append(code)
                total -= size
        for code in doomed:
            shutil.rmtree(self.snap_dir / code, ignore_errors=True)
        if doomed:
            self._db.executemany("DELETE FROM snapshots WHERE code = ?", [(c,) for c in doomed])
            self._db.commit()

    # ------------------------------------------------------------ 回報的狀態與對話
    # 使用者端：回報者（瀏覽器金鑰的雜湊）只看得到自己的回報。沒帶金鑰送的回報（reporter 是 "ip:…"）誰都看不到。
    # 未讀：使用者端是「有比 user_seen 新的開發者訊息或狀態變更」；開發者端是「還沒打開過（admin_seen = -1）
    # 或有比 admin_seen 新的使用者訊息」。打開那則回報（thread）才算看過。
    _UNREAD_USER = ("EXISTS (SELECT 1 FROM report_messages m WHERE m.code = s.code AND m.author <> 'user'"
                    " AND m.id > s.user_seen)")
    _UNREAD_ADMIN = ("(s.admin_seen < 0 OR EXISTS (SELECT 1 FROM report_messages m WHERE m.code = s.code"
                     " AND m.author = 'user' AND m.id > s.admin_seen))")

    def _report(self, code: str, owner: str | None) -> tuple | None:
        """(code, reporter, files, note, character, map_name, version, status, fixed_in, created_at)；
        owner 給了就只找這個回報者的。呼叫前要拿著鎖。"""
        sql = ("SELECT code, reporter, files, note, character, map_name, version, status, fixed_in, created_at"
               " FROM snapshots WHERE code = ? AND kind = 'report'")
        args: tuple = (code,)
        if owner is not None:
            sql += " AND reporter = ?"
            args += (owner,)
        return self._db.execute(sql, args).fetchone()

    def _messages(self, code: str) -> list[dict]:
        rows = self._db.execute(
            "SELECT id, author, body, files, created_at FROM report_messages WHERE code = ? ORDER BY id", (code,)).fetchall()
        return [{"id": i, "author": a, "body": b, "files": f.split(",") if f else [], "at": t}
                for i, a, b, f, t in rows]

    def my_reports(self, owner: str) -> dict:
        """「我的回報」：這個回報者的回報，新的在前；unread 是有沒讀的開發者訊息或狀態變更的回報數。"""
        with self._lock:
            rows = self._db.execute(
                f"SELECT s.code, s.status, s.created_at, s.note, s.character, s.map_name, s.fixed_in, {self._UNREAD_USER},"
                " (SELECT COUNT(*) FROM report_messages m WHERE m.code = s.code)"
                " FROM snapshots s WHERE s.kind = 'report' AND s.reporter = ? ORDER BY s.created_at DESC LIMIT ?",
                (owner, REPORT_MINE)).fetchall()
        reports = [{"code": c, "status": st, "at": at, "note": note, "character": ch, "mapName": mp or "",
                    "fixedIn": fx, "unread": bool(un), "messages": n}
                   for c, st, at, note, ch, mp, fx, un, n in rows]
        return {"reports": reports, "unread": sum(r["unread"] for r in reports)}

    def report_thread(self, code: str, owner: str | None = None, *, admin: bool = False) -> dict | None:
        """一則回報的內容與整段對話，順便記成看過了。owner 給了就只找這個回報者的（使用者端）；
        admin 是開發者打開的，另外帶狀態、log 與所有檔名。找不到回 None。"""
        with self._lock:
            row = self._report(code, owner)
            if row is None:
                return None
            code, reporter, files, note, character, map_name, version, status, fixed_in, created_at = row
            messages = self._messages(code)
            last = messages[-1]["id"] if messages else 0
            column = "admin_seen" if admin else "user_seen"
            seen = self._db.execute(f"SELECT {column} FROM snapshots WHERE code = ?", (code,)).fetchone()[0]
            self._db.execute(f"UPDATE snapshots SET {column} = MAX({column}, ?) WHERE code = ?", (last, code))
            self._db.commit()
            # 開發者端順便列出這個回報者（同一個金鑰）上傳過紀錄的角色
            characters = [c for (c,) in self._db.execute(
                "SELECT DISTINCT character FROM records WHERE owner = ? ORDER BY character", (reporter,))] if admin else []
        names = files.split(",") if files else []
        out = {"code": code, "status": status, "at": created_at, "note": note, "character": character,
               "mapName": map_name or "", "version": version, "fixedIn": fixed_in, "messages": messages,
               "seen": seen,     # 打開前看到第幾則：比它新的、對方寫的是這次才看到的
               "files": [n for n in names if REPORT_USER_FILE.match(n)]}
        if admin:
            out["files"] = names
            out["reporter"] = reporter
            out["characters"] = characters
            folder = self.snap_dir / code if self.snap_dir is not None else None
            for key, name in (("state", "state.json"), ("text", "report.txt")):
                try:
                    out[key] = (folder / name).read_text(encoding="utf-8") if folder else ""
                except OSError:
                    out[key] = ""
        return out

    def add_message(self, code: str, author: str, body: str, images: list[bytes], ip: str,
                    owner: str | None = None, now_ms: int | None = None) -> dict | None:
        """回報底下加一則對話（author 是 user 或 dev），圖寫進那則回報的資料夾。owner 給了就要是這個回報者的回報，
        不是回 None。寫的人自己那邊算看過了（不會因為自己的訊息亮紅點）。"""
        if self.snap_dir is None:
            raise Full("沒有放回報的地方")
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with self._lock:
            row = self._report(code, owner)
            if row is None:
                return None
            if author == "user":
                daily = self._db.execute(
                    "SELECT COUNT(*) FROM report_messages m JOIN snapshots s ON s.code = m.code"
                    " WHERE s.reporter = ? AND m.author = 'user' AND m.created_at > ?",
                    (row[1], now_ms - DAY_MS)).fetchone()[0]
                if daily >= MESSAGE_DAILY:
                    raise Busy("今天補充的已經夠多了，明天再來")
            if images:
                self._check_room()
                if shutil.disk_usage(self.snap_dir).free < self.min_free:
                    raise Full("磁碟空間不足")
            cur = self._db.execute(
                "INSERT INTO report_messages (code, author, body, ip, created_at) VALUES (?, ?, ?, ?, ?)",
                (code, author, body, ip, now_ms))
            message_id = cur.lastrowid
            names = [f"m{message_id}-{i}.jpg" for i in range(1, len(images) + 1)]
            if images:
                folder = self.snap_dir / code
                folder.mkdir(parents=True, exist_ok=True)
                for name, data in zip(names, images):
                    (folder / name).write_bytes(data)
                self._db.execute("UPDATE report_messages SET files = ? WHERE id = ?", (",".join(names), message_id))
                self._db.execute("UPDATE snapshots SET bytes = bytes + ? WHERE code = ?",
                                 (sum(len(d) for d in images), code))
            column = "user_seen" if author == "user" else "admin_seen"
            self._db.execute(f"UPDATE snapshots SET {column} = MAX({column}, ?) WHERE code = ?", (message_id, code))
            self._db.commit()
        return {"id": message_id, "author": author, "body": body, "files": names, "at": now_ms}

    def set_report_status(self, code: str, status: str, fixed_in: str = "", now_ms: int | None = None) -> dict | None:
        """開發者改回報的狀態；對話裡留一則系統訊息（使用者那邊會亮紅點）。處理完畢可以帶修正的版本。
        狀態跟版本都沒變就不留訊息。找不到回 None，回傳那則系統訊息（沒變是 {}）。"""
        if status not in REPORT_STATUSES:
            raise Invalid("status 不對")
        if fixed_in and (status != "done" or not FIXED_IN.match(fixed_in)):
            raise Invalid("修正版本要是像 0.59.5 的版本號，而且只有處理完畢才填")
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with self._lock:
            row = self._report(code, None)
            if row is None:
                return None
            if (row[7], row[8]) == (status, fixed_in):
                return {}
            body = f"狀態改成「{REPORT_STATUSES[status]}」"
            if fixed_in:
                body += f"：已在 v{fixed_in} 修正，重新整理網頁就會生效"
            self._db.execute("UPDATE snapshots SET status = ?, fixed_in = ? WHERE code = ?", (status, fixed_in, code))
            cur = self._db.execute(
                "INSERT INTO report_messages (code, author, body, created_at) VALUES (?, 'system', ?, ?)",
                (code, body, now_ms))
            self._db.execute("UPDATE snapshots SET admin_seen = MAX(admin_seen, ?) WHERE code = ?", (cur.lastrowid, code))
            self._db.commit()
        return {"id": cur.lastrowid, "author": "system", "body": body, "files": [], "at": now_ms}

    def report_file(self, code: str, name: str, owner: str | None = None) -> bytes | None:
        """回報資料夾裡的一個檔。owner 給了（使用者端）就只給這個回報者的、而且只給畫面與圖。"""
        if self.snap_dir is None or (owner is not None and not REPORT_USER_FILE.match(name)):
            return None
        with self._lock:
            row = self._report(code, owner)
            if row is None:
                return None
            allowed = set(row[2].split(",")) if row[2] else set()
            for (files,) in self._db.execute("SELECT files FROM report_messages WHERE code = ? AND files <> ''", (code,)):
                allowed.update(files.split(","))
        if name not in allowed:
            return None
        try:
            return (self.snap_dir / code / name).read_bytes()
        except OSError:
            return None

    def admin_reports(self, status: str = "") -> dict:
        """後臺的回報列表：沒看過的排前面，再照時間新的在前；unread 是有沒看過東西的回報數。"""
        where = " AND s.status = ?" if status else ""
        with self._lock:
            rows = self._db.execute(
                f"SELECT s.code, s.status, s.created_at, s.note, s.character, s.map_name, s.version, s.fixed_in,"
                f" s.reporter, {self._UNREAD_ADMIN} AS unread,"
                " (SELECT COUNT(*) FROM report_messages m WHERE m.code = s.code),"
                " (SELECT MAX(created_at) FROM report_messages m WHERE m.code = s.code)"
                f" FROM snapshots s WHERE s.kind = 'report'{where} ORDER BY unread DESC, s.created_at DESC",
                (status,) if status else ()).fetchall()
            unread = self._db.execute(
                f"SELECT COUNT(*) FROM snapshots s WHERE s.kind = 'report' AND {self._UNREAD_ADMIN}").fetchone()[0]
        return {"unread": unread, "rows": [
            {"code": c, "status": st, "at": at, "note": note, "character": ch, "mapName": mp or "", "version": v,
             "fixedIn": fx, "reporter": rp, "unread": bool(un), "messages": n, "lastAt": last}
            for c, st, at, note, ch, mp, v, fx, rp, un, n, last in rows]}

    def admin_unread(self) -> int:
        with self._lock:
            return self._db.execute(
                f"SELECT COUNT(*) FROM snapshots s WHERE s.kind = 'report' AND {self._UNREAD_ADMIN}").fetchone()[0]

    # ------------------------------------------------------------ 後臺
    def set_admin(self, username: str, password: str, now_ms: int | None = None) -> None:
        """設定後臺唯一的一組帳號密碼（已經有就蓋掉）。帳號存明文，密碼存 SHA-256。"""
        username = username.strip()
        if not username or len(username) > 64 or any(ord(ch) < 32 for ch in username):
            raise ValueError("帳號要是 1 到 64 個字、不能有控制字元")
        if not password:
            raise ValueError("密碼是空的")
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with self._lock:
            self._db.execute(
                "INSERT INTO admin (id, username, password_sha256, updated_at) VALUES (1, ?, ?, ?)"
                " ON CONFLICT (id) DO UPDATE SET username = excluded.username,"
                " password_sha256 = excluded.password_sha256, updated_at = excluded.updated_at",
                (username, hash_password(password), now_ms))
            self._db.commit()

    def check_admin(self, username: str, password: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT username, password_sha256 FROM admin WHERE id = 1").fetchone()
        if not row:
            return False
        # 兩個都比完才回，帳號錯跟密碼錯花的時間一樣
        same_user = hmac.compare_digest(row[0].encode("utf-8"), username.encode("utf-8"))
        same_password = hmac.compare_digest(row[1], hash_password(password))
        return same_user and same_password

    def has_admin(self) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM admin WHERE id = 1").fetchone() is not None

    def admin_records(self, *, q: str = "", character: str = "", ip: str = "", owner: str = "",
                      status: str = "", limit: int = 100, offset: int = 0) -> dict:
        """原始紀錄，最新收到的在前。q 比對角色、地圖、職業、uid 的一部分；owner 給 "-" 是沒有金鑰的。"""
        where, args = [], []
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(character LIKE ? ESCAPE '\\' OR map_name LIKE ? ESCAPE '\\'"
                         " OR job LIKE ? ESCAPE '\\' OR uid LIKE ? ESCAPE '\\')")
            args += [like] * 4
        if character:
            where.append("character = ?")
            args.append(character)
        if ip:
            where.append("ip = ?")
            args.append(ip)
        if owner == "-":
            where.append("owner IS NULL")
        elif owner:
            where.append("owner = ?")
            args.append(owner)
        if status == "counted":
            where.append("status = ''")
        elif status == "uncounted":
            where.append("status <> ''")
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        cols = ("uid", "character", "job", "level", "map_id", "map_name", "start_at", "end_at", "cum_net",
                "active_sec", "idle_sec", "ip", "received_at", "owner", "status", "boost15_sec", "boost2_sec", "prayer_sec")
        with self._lock:
            total = self._db.execute(f"SELECT COUNT(*) FROM records{clause}", args).fetchone()[0]
            rows = self._db.execute(
                f"SELECT {', '.join(cols)} FROM records{clause}"
                " ORDER BY received_at DESC, end_at DESC, uid LIMIT ? OFFSET ?",
                (*args, limit, offset)).fetchall()
        return {"total": total, "rows": [dict(zip(cols, row)) for row in rows]}

    def admin_people(self, by: str) -> list[dict]:
        """依使用者（瀏覽器金鑰的雜湊；沒有金鑰的是空字串）、角色或 IP 彙整紀錄，最近有上傳的在前。"""
        if by not in ("owner", "character", "ip"):
            raise ValueError(by)
        with self._lock:
            rows = self._db.execute(
                "SELECT character, job, level, owner, ip, received_at, cum_net, status FROM records ORDER BY end_at"
            ).fetchall()
        groups: dict[str, dict] = {}
        for character, job, level, owner, ip, received, exp, status in rows:
            key = {"owner": owner or "", "character": character, "ip": ip}[by]
            g = groups.get(key)
            if g is None:
                g = groups[key] = {"key": key, "records": 0, "counted": 0, "exp": 0, "job": "", "level": None,
                                   "characters": set(), "owners": set(), "ips": set(),
                                   "firstSeen": received, "lastSeen": received}
            g["records"] += 1
            g["exp"] += exp
            if not status:
                g["counted"] += 1
            if job:
                g["job"] = job          # 照 end_at 排，最後留下的是最近一筆的職業
            if level is not None and (g["level"] is None or level > g["level"]):
                g["level"] = level
            g["characters"].add(character)
            g["owners"].add(owner or "")
            g["ips"].add(ip)
            g["firstSeen"] = min(g["firstSeen"], received)
            g["lastSeen"] = max(g["lastSeen"], received)
        out = []
        for g in groups.values():
            for name in ("characters", "owners", "ips"):
                g[name] = sorted(g[name])
            out.append(g)
        out.sort(key=lambda g: (-g["lastSeen"], g["key"]))
        return out

    def notices(self, *, everything: bool = False) -> list[dict]:
        """公告，新的在前。網頁只拿沒隱藏的最新 NOTICE_PUBLIC 則；後臺拿全部。"""
        sql = "SELECT id, title, body, hidden, created_at, updated_at FROM notices"
        sql += " ORDER BY id DESC" if everything else f" WHERE hidden = 0 ORDER BY id DESC LIMIT {NOTICE_PUBLIC}"
        with self._lock:
            rows = self._db.execute(sql).fetchall()
        if everything:
            return [{"id": i, "title": t, "body": b, "hidden": bool(h), "created_at": c, "updated_at": u}
                    for i, t, b, h, c, u in rows]
        return [{"id": i, "title": t, "body": b, "at": c} for i, t, b, h, c, u in rows]

    def add_notice(self, notice: dict, now_ms: int | None = None) -> int:
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        with self._lock:
            cur = self._db.execute("INSERT INTO notices (title, body, hidden, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                                   (notice["title"], notice["body"], notice.get("hidden", 0), now_ms, now_ms))
            self._db.commit()
            return cur.lastrowid

    def update_notice(self, notice_id: int, changes: dict, now_ms: int | None = None) -> bool:
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        cols = [k for k in ("title", "body", "hidden") if k in changes]
        with self._lock:
            cur = self._db.execute(
                f"UPDATE notices SET {', '.join(f'{k} = ?' for k in cols)}, updated_at = ? WHERE id = ?",
                (*[changes[k] for k in cols], now_ms, notice_id))
            self._db.commit()
            return cur.rowcount > 0

    def delete_notice(self, notice_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM notices WHERE id = ?", (notice_id,))
            self._db.commit()
            return cur.rowcount > 0

    def count(self, *, counted: bool = False) -> int:
        with self._lock:
            where = " WHERE status = ''" if counted else ""
            return self._db.execute(f"SELECT COUNT(*) FROM records{where}").fetchone()[0]

    def boards(self, days: int | None = None, limit: int = 50, now_ms: int | None = None,
               period: str | None = None) -> dict:
        """三個榜，每個角色一列。period 給了（week、month）就只算結束時間在這一週（週一起）、這個月內的紀錄，
        沒給 period 但給了 days 就只算最近這幾天內的。不算數的紀錄（status 不是空的）不看。"""
        now = time.monotonic()
        key = (period, days, limit)
        with self._lock:
            hit = self._boards.get(key)
            if hit and now - hit[0] < BOARD_TTL and now_ms is None:
                return hit[1]
            now_ms = int(time.time() * 1000) if now_ms is None else now_ms
            since = window_start(now_ms, period, days)
            # 職業取該角色最近一筆有讀到職業的（轉職後名字不變、職業會變）
            job = ("(SELECT job FROM records j WHERE j.character = r.character AND j.job <> '' AND j.status = ''"
                   " ORDER BY j.end_at DESC LIMIT 1)")
            exp = self._db.execute(
                f"SELECT character, {job}, MAX(level), SUM(cum_net) AS total, SUM(active_sec), COUNT(*)"
                " FROM records r WHERE end_at >= ? AND status = '' GROUP BY character ORDER BY total DESC, character LIMIT ?",
                (since, limit),
            ).fetchall()
            # 只有一個 MAX() 時，SQLite 保證沒聚合的欄位取自最大值那一列，所以等級、地圖是那一筆紀錄的
            rate = self._db.execute(
                "SELECT character, job, level, map_name, MAX(cum_net * 3600.0 / active_sec) AS best,"
                " active_sec, end_at, boost15_sec, boost2_sec, prayer_sec"
                " FROM records r WHERE end_at >= ? AND status = ''"
                " GROUP BY character ORDER BY best DESC, character LIMIT ?",
                (since, limit),
            ).fetchall()
            level = self._db.execute(
                f"SELECT character, {job}, MAX(level) AS top, MIN(end_at)"
                " FROM records r WHERE end_at >= ? AND status = ''"
                " GROUP BY character ORDER BY top DESC, character LIMIT ?",
                (since, limit),
            ).fetchall()
            out = {
                "days": days,
                "period": period,
                "since": since,
                "exp": [
                    {"character": c, "job": j or "", "level": lv, "exp": total, "activeSec": round(sec), "records": n}
                    for c, j, lv, total, sec, n in exp
                ],
                "rate": [
                    {"character": c, "job": j, "level": lv, "mapName": m, "rate": round(best),
                     "activeSec": round(sec), "endAt": end, "boost15Sec": _round(b15), "boost2Sec": _round(b2),
                     "prayerSec": _round(pr)}
                    for c, j, lv, m, best, sec, end, b15, b2, pr in rate
                ],
                "level": [{"character": c, "job": j or "", "level": top} for c, j, top, _ in level],
            }
            # 這次回應裡出現的角色有設造型的都附上：頒獎台畫全身，名單畫頭像
            names = sorted({row[0] for board in (exp, rate, level) for row in board})
            looks = self._db.execute(
                f"SELECT character, look FROM looks WHERE character IN ({','.join('?' * len(names))})", names,
            ).fetchall() if names else []
            out["looks"] = {c: json.loads(look) for c, look in looks}
            self._boards[key] = (now, out)
            return out

    def runway(self) -> dict:
        """名模伸展台：設了造型的角色，附上職業與等級。跟排行榜一樣快取一分鐘，設造型時清掉。

        只列有算數紀錄的：名字讀錯時替讀錯的名字設了造型，紀錄改回正確名字後，造型會留在一個沒有紀錄的名字上。
        """
        now = time.monotonic()
        key = ("runway",)
        with self._lock:
            hit = self._boards.get(key)
            if hit and now - hit[0] < BOARD_TTL:
                return hit[1]
            rows = self._db.execute(
                "SELECT l.character, l.look,"
                " (SELECT job FROM records j WHERE j.character = l.character AND j.job <> '' AND j.status = ''"
                "  ORDER BY j.end_at DESC LIMIT 1),"
                " (SELECT MAX(level) FROM records v WHERE v.character = l.character AND v.status = '')"
                " FROM looks l WHERE EXISTS (SELECT 1 FROM records r WHERE r.character = l.character AND r.status = '')"
                " ORDER BY l.character",
            ).fetchall()
            out = {"characters": [{"character": c, "job": j or "", "level": lv, "look": json.loads(look)}
                                  for c, look, j, lv in rows]}
            self._boards[key] = (now, out)
            return out

    def training(self, days: int | None = None, job: str | None = None, level: int | None = None,
                 limit: int = 100, now_ms: int | None = None, period: str | None = None) -> dict:
        """練功榜：同一張地圖、同一個職業、同一個等級區間的紀錄合起來，總經驗 ÷ 總活躍時間，效率高的在前。

        地圖用名字分（同一張圖的像素指紋可能不只一個）；不算數的紀錄（沒讀到地圖、職業或等級、女神組隊任務等）不看。
        job、level 給了就只看那個職業、那個等級所在的區間。jobs、levels 是這段期間內有資料的選項，給網頁做篩選。
        """
        now = time.monotonic()
        key = ("training", period, days, job, level, limit)
        with self._lock:
            hit = self._boards.get(key)
            if hit and now - hit[0] < BOARD_TTL and now_ms is None:
                return hit[1]
            now_ms = int(time.time() * 1000) if now_ms is None else now_ms
            since = window_start(now_ms, period, days)
            base = "end_at >= ? AND status = ''"
            band = f"(level - 1) / {LEVEL_BAND}"
            where, args = base, [since]
            if job:
                where += " AND job = ?"
                args.append(job)
            if level:
                where += f" AND {band} = ?"
                args.append((level - 1) // LEVEL_BAND)
            rows = self._db.execute(
                f"SELECT map_name, job, {band} AS band, SUM(cum_net) * 3600.0 / SUM(active_sec) AS rate,"
                " SUM(cum_net), SUM(active_sec), COUNT(*), COUNT(DISTINCT character),"
                " SUM(boost15_sec), SUM(boost2_sec), SUM(prayer_sec)"
                f" FROM records WHERE {where} GROUP BY map_name, job, band"
                " ORDER BY rate DESC, map_name, job LIMIT ?",
                (*args, limit),
            ).fetchall()
            jobs = [j for (j,) in self._db.execute(f"SELECT DISTINCT job FROM records WHERE {base} ORDER BY job", (since,))]
            bands = [b for (b,) in self._db.execute(
                f"SELECT DISTINCT {band} AS band FROM records WHERE {base} ORDER BY band", (since,))]
            out = {
                "days": days,
                "period": period,
                "since": since,
                "jobs": jobs,
                "levels": [b * LEVEL_BAND + 1 for b in bands],
                "rows": [
                    {"mapName": m, "job": j, "levelFrom": b * LEVEL_BAND + 1, "levelTo": (b + 1) * LEVEL_BAND,
                     "rate": round(rate), "exp": total, "activeSec": round(sec), "records": n, "characters": who,
                     "boost15Sec": _round(b15), "boost2Sec": _round(b2), "prayerSec": _round(pr)}
                    for m, j, b, rate, total, sec, n, who, b15, b2, pr in rows
                ],
            }
            # 篩選條件是使用者給的，組合沒有上限；快取太多就整個清掉，免得被亂給的條件塞滿記憶體
            if len(self._boards) > 200:
                self._boards.clear()
            self._boards[key] = (now, out)
            return out


def discord_webhook() -> str | None:
    """Discord webhook 網址：環境變數優先，再來是 app.py 旁邊的 discord_webhook.txt；都沒有或格式不對回 None。"""
    url = os.environ.get(DISCORD_ENV, "").strip()
    if not url:
        try:
            url = (Path(__file__).resolve().parent / "discord_webhook.txt").read_text(encoding="utf-8").strip()
        except OSError:
            return None
    return url if url.startswith(DISCORD_PREFIXES) else None


def _multipart(payload: dict, files: list[tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = "prisondiary" + secrets.token_hex(12)
    chunks = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
        "Content-Type: application/json\r\n\r\n".encode("utf-8"),
        json.dumps(payload, ensure_ascii=False).encode("utf-8"), b"\r\n",
    ]
    for index, (name, data, ctype) in enumerate(files):
        chunks += [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[{index}]\"; filename=\"{name}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"),
            data, b"\r\n",
        ]
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def discord_message(code: str, snap: dict, state: dict) -> tuple[dict, list[tuple[str, bytes, str]]]:
    """一則回報要送給 Discord 的內容：文字、整張畫面、使用者附的圖、狀態與 log、裁切圖（Discord 一則最多 10 個附件）。"""
    def show(value: object) -> str:
        return str(value) if value not in (None, "") else "--"

    lines = [
        f"**回報 #{code}**　v{snap['version']}",
        f"{show(state.get('character'))}｜{show(state.get('job'))}｜Lv. {show(state.get('level'))}｜{show(state.get('mapName'))}",
    ]
    if snap["note"]:
        lines += ["> " + line for line in snap["note"].splitlines()]
    content = "\n".join(lines)
    if len(content) > 1900:
        content = content[:1900] + "…（完整描述在 report.txt）"
    files: list[tuple[str, bytes, str]] = []
    if snap["frame"]:
        files.append(("frame.jpg", snap["frame"], "image/jpeg"))
    for i, data in enumerate(snap["attachments"], 1):
        files.append((f"attach-{i}.jpg", data, "image/jpeg"))
    text = f"{snap['note']}\n\n----- state -----\n{snap['state']}\n\n----- log -----\n{snap['log']}\n"
    files.append(("report.txt", text.encode("utf-8"), "text/plain; charset=utf-8"))
    for name, data in list(snap["crops"].items())[: 10 - len(files)]:
        ext = crop_ext(data)
        files.append((f"{name}.{ext}", data, "image/jpeg" if ext == "jpg" else "image/png"))
    payload = {
        "content": content,
        "allowed_mentions": {"parse": []},     # 使用者寫的描述裡有 @everyone 也不會真的通知
        "attachments": [{"id": i, "filename": name} for i, (name, _, _) in enumerate(files)],
    }
    return payload, files


def discord_reply_message(code: str, body: str, images: list[bytes]) -> tuple[dict, list[tuple[str, bytes, str]]]:
    """回報者在回報底下補充的一則訊息要送給 Discord 的內容。"""
    lines = [f"**回報 #{code} 的補充**"] + ["> " + line for line in (body or "（只有圖）").splitlines()]
    content = "\n".join(lines)
    if len(content) > 1900:
        content = content[:1900] + "…"
    files = [(f"reply-{i}.jpg", data, "image/jpeg") for i, data in enumerate(images, 1)]
    payload = {
        "content": content,
        "allowed_mentions": {"parse": []},
        "attachments": [{"id": i, "filename": name} for i, (name, _, _) in enumerate(files)],
    }
    return payload, files


def relay_reply_to_discord(url: str, code: str, body: str, images: list[bytes]) -> None:
    payload, files = discord_reply_message(code, body, images)
    _post_discord(url, code, payload, files)


def relay_to_discord(url: str, code: str, snap: dict, state: dict) -> None:
    """在背景執行緒裡送；失敗只寫一行 log（回報已經存在主機上了）。"""
    payload, files = discord_message(code, snap, state)
    _post_discord(url, code, payload, files)


def _post_discord(url: str, code: str, payload: dict, files: list[tuple[str, bytes, str]]) -> None:
    body, ctype = _multipart(payload, files)
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": ctype, "User-Agent": "PrisonDiary-backend (https://github.com/andy971029/PrisonDiary, 1)",
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=30) as res:
                res.read()
            return
        except Exception as err:  # noqa: BLE001 - 網路錯誤、Discord 回 4xx/5xx 都一樣只記下來
            if attempt:
                print(f"Discord 轉發 #{code} 失敗：{err}", file=sys.stderr, flush=True)
            else:
                time.sleep(5)


# ------------------------------------------------------------ 當期活動（官網的機率說明）
# 官網活動頁是 Vue 從 /api/EventAd/GetDetail?EventADID= 拿 JSON 畫的，那支沒有 CORS，網頁抓不到，所以由這裡代抓。
# 每期換檔 ID 都會變，不寫死：從官網導覽列的資料檔找「機率商品說明」那頁（找不到就用 EVENT_INDEX_ID），
# 它的連結指到當期的機率頁，每個機率頁的連結又列出當期全部的分類（皇家美容院、閃亮彗星、神秘商人…），照名字找。
EVENT_SITE = "https://maplestoryclassic-event.beanfun.com"
EVENT_NAVBAR = "https://tw.hicdn.beanfun.com/beanfun/GamaWWW/maplestoryclassic/web/js/navbarData.js"
EVENT_INDEX_ID = 17816
EVENT_INDEX_LABEL = "機率商品說明"
EVENT_PAGES = (("royal", "美容院"), ("comet", "彗星"), ("merchant", "神秘商人"),
               ("wish", "祈願星"))
EVENT_HOUR = 16                   # 每天台灣時間 16:00 後換新（維護多半在這之前結束）
EVENT_TZ = 8 * 3600               # 台灣時間 UTC+8，沒有夏令時間
EVENT_RETRY = 10 * 60             # 抓失敗的話 10 分鐘內不再去官網（有舊的就先給舊的）
EVENT_TICK = 10 * 60              # 背景執行緒多久看一次要不要換新
EVENT_TIMEOUT = 8
EVENT_SKIP = {"名稱", "機率", "道具名稱", "等級", "裝備等級", "彗星碎片數量", "保證流星機率", "-"}


def _event_get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (PrisonDiary-backend)"})
    with urllib.request.urlopen(request, timeout=EVENT_TIMEOUT) as res:
        return res.read(2 * 1024 * 1024)


def _event_id(url: str) -> int | None:
    """只認官網活動站的 eventAdId 連結；其他網址一律不跟。"""
    parts = urlsplit(url or "")
    if parts.scheme != "https" or parts.netloc.lower() != urlsplit(EVENT_SITE).netloc:
        return None
    for key, values in parse_qs(parts.query).items():
        if key.lower() == "eventadid" and values and values[0].isdigit():
            return int(values[0])
    return None


class _EventTable(HTMLParser):
    """把機率表攤成 [(段落, 性別, 名稱)]。名稱是有機率欄的表格裡、不是機率／等級／標題的格子；
    段落看前面出現過的字：皇家美髮、皇家整形、閃亮彗星、璀璨彗星。皇家美容院的段落標題帶 (男)/(女)，
    記成性別 0／1，其他是 None。"""

    MARKS = (("皇家美髮", "hair"), ("皇家整形", "face"), ("閃亮彗星", "shiny"), ("璀璨彗星", "bright"))

    def __init__(self, section: str) -> None:
        super().__init__(convert_charrefs=True)
        self.section = section
        self.sex: int | None = None
        self.cell: str | None = None
        self.tables: list[list[tuple[str, int | None, str]]] = []
        self.depth = 0

    def _mark(self, text: str) -> bool:
        for word, section in self.MARKS:
            if word in text:
                self.section = section
                self.sex = 0 if "男" in text else 1 if "女" in text else None
                return True
        return False

    def handle_starttag(self, tag, attrs) -> None:
        if tag == "table":
            self.depth += 1
            self.tables.append([])
        elif tag in ("td", "th") and self.depth:
            self.cell = ""
        elif tag == "br" and self.cell is not None:
            self.cell += " "

    def handle_endtag(self, tag) -> None:
        if tag in ("td", "th") and self.cell is not None:
            text = re.sub(r"\s+", " ", self.cell.replace("\xa0", " ")).strip()
            self.cell = None
            if text and not self._mark(text):
                self.tables[-1].append((self.section, self.sex, text))
        elif tag == "table" and self.depth:
            self.depth -= 1

    def handle_data(self, data) -> None:
        if self.cell is not None:
            self.cell += data
        else:
            self._mark(data)

    def names(self) -> list[tuple[str, int | None, str]]:
        out = []
        for cells in self.tables:
            if not any(re.fullmatch(r"[\d.]+\s*%", text) for _, _, text in cells):
                continue      # 沒有機率欄的表（例如彗星碎片的兌換表）
            for section, sex, text in cells:
                if (re.fullmatch(r"[\d.]+\s*%?", text) or re.fullmatch(r"[SABCD]", text)
                        or text in EVENT_SKIP or text.startswith("*")):
                    continue
                out.append((section, sex, text))
        return out


def parse_event_page(data: dict, kind: str) -> dict[str, dict]:
    """一頁 GetDetail 的 data → {段落: {"names": [...], "period": "...", "sex"?: {名稱: [0 男／1 女]}}}。
    sex 只有皇家美髮、皇家整形有：同一個名字男女兩邊都有就是 [0, 1]。"""
    start = {"royal": "hair", "comet": "shiny", "merchant": "merchant", "wish": "wish"}[kind]
    parser = _EventTable(start)
    period = ""
    for topic in data.get("topics") or []:
        content = str(topic.get("topicContent") or "")
        if not period:
            text = re.sub(r"<[^>]+>", " ", content).replace("&nbsp;", " ")
            found = re.search(r"\d{4}/\d{1,2}/\d{1,2}[^~～]*[~～][^<\n]*?(?:\d{1,2}:\d{2}|維護[前後])", text)
            if found:
                period = re.sub(r"\s+", "", found.group(0))
        parser.feed(content)
    parser.close()
    out: dict[str, dict] = {}
    for section, sex, name in parser.names():
        if kind == "royal" and section not in ("hair", "face"):
            continue
        if kind == "comet" and section not in ("shiny", "bright"):
            continue
        group = out.setdefault(section, {"names": [], "period": period})
        if name not in group["names"]:
            group["names"].append(name)
        if sex is not None:
            sexes = group.setdefault("sex", {}).setdefault(name, [])
            if sex not in sexes:
                sexes.append(sex)
                sexes.sort()
    return out


def event_boundary(now: float) -> float:
    """now 之前（含）最近一次的台灣時間 EVENT_HOUR 點整。"""
    day = (now + EVENT_TZ) // 86400 * 86400 - EVENT_TZ
    at = day + EVENT_HOUR * 3600
    return at if at <= now else at - 86400


class EventFeed:
    """當期活動（皇家美髮、皇家整形、閃亮彗星、璀璨彗星、神秘商人、祈願星）的道具名單。一天換一次：
    上次抓的時間早於最近一次的台灣時間 16:00 就重抓（服務剛啟動時也抓）。:meth:`run` 是背景執行緒，
    16:00 一過就自己抓，不用等有人開網頁。一次更新最多打官網 7 次（導覽列、機率商品說明、
    可能多一頁找連結、四個機率頁），同時只有一個人在抓。"""

    def __init__(self, fetch=_event_get, clock=time.time) -> None:
        self.fetch = fetch
        self.clock = clock
        self._lock = threading.Lock()
        self._data: dict | None = None
        self._at = 0.0
        self._failed = 0.0

    def _detail(self, ad_id: int) -> dict:
        raw = json.loads(self.fetch(f"{EVENT_SITE}/api/EventAd/GetDetail?EventADID={ad_id}").decode("utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("data"), dict):
            raise ValueError(f"EventAd {ad_id} 沒有資料")
        return raw["data"]

    def _index_id(self) -> int:
        try:
            text = self.fetch(EVENT_NAVBAR).decode("utf-8", "replace")
            found = re.search(r'label:\s*"' + EVENT_INDEX_LABEL + r'"\s*,\s*href:\s*"([^"]+)"', text)
            ad_id = _event_id(found.group(1)) if found else None
            if ad_id:
                return ad_id
        except Exception:  # noqa: BLE001 - 導覽列讀不到就用記下來的那頁
            pass
        return EVENT_INDEX_ID

    @staticmethod
    def _links(data: dict) -> list[tuple[str, int]]:
        out = []
        for link in data.get("links") or []:
            ad_id = _event_id(str(link.get("linkUrl") or "")) if isinstance(link, dict) else None
            if ad_id:
                out.append((str(link.get("linkName") or ""), ad_id))
        return out

    def _collect(self) -> dict:
        links = self._links(self._detail(self._index_id()))
        pages: dict[str, int] = {}

        def match(found: list[tuple[str, int]]) -> None:
            for kind, word in EVENT_PAGES:
                for name, ad_id in found:
                    if kind not in pages and word in name:
                        pages[kind] = ad_id

        match(links)
        if len(pages) < len(EVENT_PAGES) and links:
            match(self._links(self._detail(links[0][1])))   # 機率頁的連結列著當期全部分類
        groups: dict[str, dict] = {}
        for kind, _ in EVENT_PAGES:
            if kind not in pages:
                continue
            for section, group in parse_event_page(self._detail(pages[kind]), kind).items():
                group["url"] = f"{EVENT_SITE}/EventAd/EventAd?eventAdId={pages[kind]}"
                groups[section] = group
        if not groups:
            raise ValueError("官網的機率頁裡找不到道具")
        return {"at": int(self.clock()), "groups": groups}

    def get(self) -> dict | None:
        with self._lock:
            now = self.clock()
            fresh = self._data is not None and self._at >= event_boundary(now)
            if not fresh and now - self._failed >= EVENT_RETRY:
                try:
                    self._data = self._collect()
                    self._at = now
                except Exception as err:  # noqa: BLE001 - 官網改版、斷線都一樣：記一行，有舊的先給舊的
                    self._failed = now
                    print(f"當期活動抓不到：{err}", file=sys.stderr, flush=True)
            return self._data

    def run(self, sleep=time.sleep) -> None:
        """背景執行緒：每 EVENT_TICK 看一次，過了 16:00 還是舊的就抓（失敗照 EVENT_RETRY 隔一下再試）。"""
        while True:
            try:
                self.get()
            except Exception as err:  # noqa: BLE001 - 執行緒不能死
                print(f"當期活動背景更新出錯：{err}", file=sys.stderr, flush=True)
            sleep(EVENT_TICK)


ZAKUM_MAPS = frozenset([280010000, 280010010, 280010011, 280010020, 280010030, 280010031, 280010040, 280010041,
                        280010050, 280010060, 280010070, 280010071, 280010080, 280010081, 280010090, 280010091,
                        280010100, 280010101, 280010110, 280010120, 280010130, 280010140, 280010150,
                        280011000, 280011001, 280011002, 280011003, 280011004, 280011005, 280011006])
ZAKUM_CODE = re.compile(r"[1-9][0-9]{3}\Z")
ZAKUM_TTL = 15 * 60.0             # 多久沒同步就當作離線，從房間拿掉、代碼可以給別人
ZAKUM_ROOM_MAX = 6                # 一間最多幾個人（遊戲裡的組隊上限）
ZAKUM_MAX_PLAYERS = 5000


class ZakumRooms:
    """炎魔前置任務第一階段的局外組隊：每個瀏覽器一組 4 位數代碼，可以加進別人的房間，同房的人共享進度。

    只放在記憶體：後端重開就全部清空，網頁下次同步時會要回原本的代碼（沒被別人拿走的話）。
    一個人的 room 就是他所在房間的代碼；沒加入別人時 room 等於自己的代碼。
    """

    def __init__(self, ttl: float = ZAKUM_TTL) -> None:
        self.ttl = ttl
        self._lock = threading.Lock()
        self._players: dict[str, dict] = {}     # owner → {code, room, name, here, done, seen}
        self._codes: dict[str, str] = {}        # code → owner
        self._resets: dict[str, tuple[int, str]] = {}   # room → (重置序號, 觸發者名稱)

    # ---- 內部（呼叫前要拿著鎖）
    def _purge(self, now: float) -> None:
        gone = [o for o, p in self._players.items() if now - p["seen"] > self.ttl]
        for owner in gone:
            code = self._players.pop(owner)["code"]
            self._codes.pop(code, None)
        if gone:
            for p in self._players.values():
                # 房主離線了：留下的人還是同一間（代碼照舊），房主回來就接著用；代碼被別人拿走前都算數
                if p["room"] != p["code"] and p["room"] not in self._codes:
                    p["room"] = p["code"]
            active_rooms = {p["room"] for p in self._players.values()}
            for r in [r for r in self._resets if r not in active_rooms]:
                self._resets.pop(r, None)

    def _player(self, owner: str, want: str | None, now: float) -> dict:
        p = self._players.get(owner)
        if p is None:
            if len(self._players) >= ZAKUM_MAX_PLAYERS:
                raise Full("組隊的人太多了，稍後再試")
            if want and ZAKUM_CODE.match(want) and want not in self._codes:
                code = want
            else:
                code = None
                for _ in range(200):
                    pick = str(secrets.randbelow(9000) + 1000)
                    if pick not in self._codes:
                        code = pick
                        break
                if code is None:
                    raise Full("房間代碼用完了，稍後再試")
            p = {"code": code, "room": code, "name": "", "here": "", "done": [], "seen": now}
            self._players[owner] = p
            self._codes[code] = owner
        p["seen"] = now
        return p

    def _members(self, room: str) -> list[tuple[str, dict]]:
        return [(o, p) for o, p in self._players.items() if p["room"] == room]

    def _view(self, owner: str, now: float) -> dict:
        me = self._players[owner]
        room = me["room"]
        members = sorted(self._members(room), key=lambda op: (op[1]["code"] != room, op[1]["code"]))
        seq, by = self._resets.get(room, (0, ""))
        return {
            "code": me["code"], "room": room, "party": len(members) > 1,
            "reset": seq, "resetBy": by,
            "members": [{"code": p["code"], "name": p["name"], "here": p["here"], "done": p["done"],
                         "me": o == owner, "host": p["code"] == room, "age": round(now - p["seen"])}
                        for o, p in members],
        }

    # ---- 對外
    def sync(self, owner: str, data: dict, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        name = _text(data, "name", 24)
        here = _text(data, "here", 40)
        done = data.get("done", [])
        if not isinstance(done, list) or len(done) > len(ZAKUM_MAPS) or not all(
                isinstance(m, int) and not isinstance(m, bool) and m in ZAKUM_MAPS for m in done):
            raise Invalid("done 要是第一階段地圖 ID 的陣列")
        client_reset = data.get("reset")
        if client_reset is not None and (not isinstance(client_reset, int) or isinstance(client_reset, bool) or client_reset < 0):
            raise Invalid("reset 要是非負整數")
        want = data.get("code")
        with self._lock:
            self._purge(now)
            p = self._player(owner, want if isinstance(want, str) else None, now)
            room_seq = self._resets.get(p["room"], (0, ""))[0]
            # 隊友剛剛重置了全隊進度、這個瀏覽器還沒收到新序號：不要把它的舊 done 寫回來
            if room_seq > 0 and client_reset is not None and client_reset < room_seq:
                p.update(name=name, here=here)
            else:
                p.update(name=name, here=here, done=sorted(set(done)))
            return self._view(owner, now)

    def reset(self, owner: str, now: float | None = None) -> dict:
        """同房任何一人按下重置進度：清掉全隊每個人的 done，並遞增房間的重置序號通知其他隊友同步清空。"""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._purge(now)
            me = self._player(owner, None, now)
            room = me["room"]
            seq = self._resets.get(room, (0, ""))[0] + 1
            by = me["name"] or f"代碼 {me['code']}"
            self._resets[room] = (seq, by)
            for _, p in self._members(room):
                p["done"] = []
                p["here"] = ""
            return self._view(owner, now)

    def join(self, owner: str, code: object, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        if not isinstance(code, str) or not ZAKUM_CODE.match(code):
            raise Invalid("房間代碼是 4 位數字")
        with self._lock:
            self._purge(now)
            me = self._player(owner, None, now)
            if code == me["code"]:
                raise Invalid("這是你自己的房間代碼")
            # 已經在隊伍裡（加入了別人，或有人加進自己的房間）就要先離開
            if me["room"] != me["code"] or len(self._members(me["code"])) > 1:
                raise Taken("已經在隊伍裡了，要先離開房間才能加入別人")
            host = self._codes.get(code)
            if host is None:
                raise LookupError("沒有這個房間代碼（對方要開著網頁）")
            room = self._players[host]["room"]   # 對方加入了別人：跟著進那一間
            if len(self._members(room)) >= ZAKUM_ROOM_MAX:
                raise Taken(f"房間已經滿了（最多 {ZAKUM_ROOM_MAX} 人）")
            me["room"] = room
            return self._view(owner, now)

    def leave(self, owner: str, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._purge(now)
            me = self._player(owner, None, now)
            if me["room"] == me["code"]:
                # 房主離開＝解散：加進來的人都回自己的房間
                for _, p in self._members(me["code"]):
                    p["room"] = p["code"]
                self._resets.pop(me["code"], None)
            else:
                old_room = me["room"]
                me["room"] = me["code"]
                if not self._members(old_room):
                    self._resets.pop(old_room, None)
            return self._view(owner, now)


class RateLimiter:
    """每個 IP 每分鐘最多幾個請求（固定視窗）。只放在記憶體，重開就歸零。"""

    def __init__(self, limit: int = RATE_LIMIT, window: float = RATE_WINDOW) -> None:
        self.limit = limit
        self.window = window
        self._lock = threading.Lock()
        self._seen: dict[str, tuple[float, int]] = {}

    def allow(self, ip: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._seen) > 10_000:
                self._seen = {k: v for k, v in self._seen.items() if now - v[0] < self.window}
            start, count = self._seen.get(ip, (now, 0))
            if now - start >= self.window:
                start, count = now, 0
            self._seen[ip] = (start, count + 1)
            return count < self.limit


def client_ip(peer: str, headers) -> str:
    """上傳者的 IP。

    走 Cloudflare Tunnel 時連進來的是本機的 cloudflared，真正的來源在標頭裡；
    只有連線來自本機時才信標頭，直接連進來的人自己填的標頭不算數。
    """
    try:
        local = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        local = False
    if local:
        for name in ("CF-Connecting-IP", "X-Forwarded-For"):
            value = (headers.get(name) or "").split(",")[0].strip()
            try:
                return str(ipaddress.ip_address(value))
            except ValueError:
                continue
    return peer


ADMIN_PAGE = r"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>服刑日誌後臺</title>
<style nonce="{{nonce}}">
:root{--bg:#f5f6f8;--fg:#1d2330;--mute:#6b7280;--line:#e0e4ea;--card:#fff;--accent:#2f6fdf;--accent-fg:#fff;--bad:#c2410c;--hover:#eef3fc}
@media (prefers-color-scheme:dark){:root{--bg:#121519;--fg:#e4e7ec;--mute:#949cab;--line:#2a3039;--card:#1a1e25;--accent:#6e9eff;--accent-fg:#0d1320;--bad:#fb923c;--hover:#222a36}}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,"Microsoft JhengHei","PingFang TC",sans-serif;display:flex;flex-direction:column;overflow:hidden}
header{display:flex;gap:10px;align-items:center;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--card);flex-wrap:wrap}
header h1{font-size:15px;margin:0 10px 0 0;font-weight:650}
nav{display:flex;gap:4px;flex-wrap:wrap}
nav button{border:0;background:none;padding:6px 12px;border-radius:6px;color:var(--mute)}
nav button.on{background:var(--hover);color:var(--fg);font-weight:600}
.spacer{flex:1}
main{flex:1;min-height:0;display:flex;flex-direction:column;padding:12px 16px 16px;gap:10px}
.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
input,select,button,textarea{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:6px;padding:5px 9px}
button{cursor:pointer}
button:disabled{opacity:.45;cursor:default}
button.primary{background:var(--accent);color:var(--accent-fg);border-color:var(--accent)}
.chip{display:inline-flex;gap:6px;align-items:center;background:var(--hover);border-radius:999px;padding:2px 4px 2px 10px}
.chip button{border:0;background:none;padding:0 6px;color:var(--mute)}
.info{color:var(--mute)}
.wrap{position:relative;flex:1;min-height:0;overflow:auto;border:1px solid var(--line);border-radius:8px;background:var(--card)}
.wrap.loading::after{content:"載入中…";position:absolute;inset:0;display:flex;align-items:center;justify-content:center;background:color-mix(in srgb,var(--card) 70%,transparent);color:var(--mute)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:5px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap;vertical-align:top}
th{position:sticky;top:0;background:var(--card);color:var(--mute);font-weight:600;z-index:1}
tr:hover td{background:var(--hover)}
td.num{text-align:right}
td.list{white-space:normal;min-width:160px;max-width:420px}
.f{color:var(--accent);cursor:pointer}
.f:hover{text-decoration:underline}
.bad{color:var(--bad)}
.mute{color:var(--mute)}
.mono{font-family:ui-monospace,Consolas,monospace;font-size:12px}
.empty{padding:40px;text-align:center;color:var(--mute)}
#login{margin:14vh auto 0;width:min(320px,calc(100% - 32px));display:grid;gap:10px;background:var(--card);padding:24px;border:1px solid var(--line);border-radius:10px}
#login h1{font-size:16px;margin:0 0 4px}
#login .err{color:var(--bad);min-height:1.5em;margin:0}
.hidden{display:none!important}
#noticeForm{display:grid;gap:8px;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px}
#noticeForm textarea{min-height:110px;resize:vertical;line-height:1.6}
#noticeForm .bar span.err{color:var(--bad)}
td.body{white-space:pre-wrap;min-width:240px;max-width:560px}
nav button{position:relative}
.badge{display:inline-block;min-width:18px;height:18px;padding:0 5px;margin-left:6px;border-radius:9px;background:#dc2626;color:#fff;font:700 11px/18px system-ui;text-align:center;vertical-align:1px}
tr.unread td{font-weight:600}
tr.unread td:first-child{box-shadow:inset 3px 0 0 #dc2626}
tr.click{cursor:pointer}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#dc2626}
.st{display:inline-block;padding:0 8px;border-radius:999px;font-size:12px;border:1px solid var(--line)}
.st.sent{color:var(--mute)}.st.working{color:#b45309;border-color:#f59e0b}.st.done{color:#15803d;border-color:#22c55e}
td.clip{max-width:380px;overflow:hidden;text-overflow:ellipsis}
.detail{padding:14px 16px;display:grid;gap:14px;align-content:start}
.detail h2{font-size:16px;margin:0}
.detail .meta{display:flex;gap:14px;flex-wrap:wrap;color:var(--mute)}
.detail .note{white-space:pre-wrap;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.pics{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start}
.pics a{display:block;border:1px solid var(--line);border-radius:6px;overflow:hidden;background:var(--bg)}
.pics img{display:block;max-height:160px;max-width:280px}
.pics.small img{max-height:60px;image-rendering:pixelated}
details pre{white-space:pre-wrap;word-break:break-all;max-height:360px;overflow:auto;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px;margin:6px 0 0}
.thread{display:grid;gap:8px}
.msg{max-width:min(620px,90%);border:1px solid var(--line);border-radius:10px;padding:8px 12px;background:var(--bg)}
.msg.dev{justify-self:end;background:var(--hover);border-color:var(--accent)}
.msg.system{justify-self:center;background:none;border:0;color:var(--mute);font-size:12px;padding:0}
.msg .who{font-size:12px;color:var(--mute);margin-bottom:2px}
.msg .text{white-space:pre-wrap}
.msg .pics{margin-top:6px}
.msg.new{box-shadow:0 0 0 2px #dc2626}
#rForm{display:grid;gap:8px}
#rForm textarea{min-height:70px;resize:vertical}
.err{color:var(--bad)}
</style>
</head>
<body>
<form id="login" class="hidden" autocomplete="on">
  <h1>服刑日誌後臺</h1>
  <input id="user" name="username" placeholder="帳號" autocomplete="username" required>
  <input id="pass" name="password" type="password" placeholder="密碼" autocomplete="current-password" required>
  <button class="primary" type="submit">登入</button>
  <p class="err" id="loginErr"></p>
</form>
<header id="top" class="hidden">
  <h1>服刑日誌後臺</h1>
  <nav id="tabs">
    <button data-tab="records" class="on">原始資料</button>
    <button data-tab="owner">使用者</button>
    <button data-tab="character">角色</button>
    <button data-tab="ip">IP</button>
    <button data-tab="notices">公告</button>
    <button data-tab="reports">回報<b class="badge hidden" id="rBadge"></b></button>
  </nav>
  <span class="spacer"></span>
  <button id="logout">登出</button>
</header>
<main id="app" class="hidden">
  <div class="bar" id="recordBar">
    <input id="q" type="search" placeholder="搜尋角色、地圖、職業、uid">
    <select id="status">
      <option value="">全部</option>
      <option value="counted">算排行榜</option>
      <option value="uncounted">不算的</option>
    </select>
    <span id="chips"></span>
    <span class="spacer"></span>
    <span class="info" id="range"></span>
    <button id="prev">上一頁</button>
    <button id="next">下一頁</button>
  </div>
  <div class="bar hidden" id="peopleBar">
    <input id="pq" type="search" placeholder="篩選">
    <span class="spacer"></span>
    <span class="info" id="pcount"></span>
  </div>
  <div class="bar hidden" id="reportBar">
    <button id="rBack" class="hidden">← 回列表</button>
    <select id="rStatus">
      <option value="">全部狀態</option>
      <option value="sent">已送出</option>
      <option value="working">處理中</option>
      <option value="done">處理完畢</option>
    </select>
    <span class="spacer"></span>
    <span class="info" id="rcount"></span>
  </div>
  <form id="noticeForm" class="hidden">
    <input id="nTitle" maxlength="60" placeholder="標題" required>
    <textarea id="nBody" maxlength="2000" placeholder="內容（換行會照樣顯示）" required></textarea>
    <div class="bar">
      <button class="primary" type="submit" id="nSave" title="使用者下次開網頁會看到，看過的不再顯示；修改內容不會讓看過的人再看一次">發布</button>
      <button type="button" id="nCancel" class="hidden">取消修改</button>
      <span class="err" id="nErr"></span>
    </div>
  </form>
  <div class="wrap" id="wrap"></div>
</main>
<script nonce="{{nonce}}">
"use strict";
const $ = (s) => document.querySelector(s);
const PAGE = 100;
const state = { tab: "records", offset: 0, total: 0, q: "", status: "", character: "", ip: "", owner: "", people: [] };
const LABEL = { character: "角色", ip: "IP", owner: "使用者" };

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") node.className = v;
    else if (k === "title") node.title = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const kid of kids) if (kid != null) node.append(kid instanceof Node ? kid : String(kid));
  return node;
}
const pad = (n) => String(n).padStart(2, "0");
function when(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
const num = (n) => (n == null ? "" : Math.round(n).toLocaleString("zh-TW"));
const mins = (sec) => (sec / 60).toFixed(1);
const short = (h) => (h ? h.slice(0, 10) : "（沒有金鑰）");

function filterLink(kind, value, text) {
  return el("span", { class: "f" + (kind === "owner" ? " mono" : ""), title: `只看這個${LABEL[kind]}的紀錄`,
    onclick: () => {
      state.character = state.ip = state.owner = "";
      state[kind] = kind === "owner" && !value ? "-" : value;
      state.offset = 0;
      switchTab("records");
    } },
    text ?? value);
}
function joinLinks(kind, values, fmt) {
  const out = el("span");
  values.forEach((v, i) => { if (i) out.append("、"); out.append(filterLink(kind, v, fmt ? fmt(v) : v)); });
  return out;
}

async function api(path, opts) {
  const res = await fetch(path, Object.assign({ credentials: "same-origin" }, opts || {}));
  if (res.status === 401 && !path.endsWith("/login")) { showLogin(); throw new Error("login"); }
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
  return data;
}

function showLogin() {
  $("#top").classList.add("hidden"); $("#app").classList.add("hidden");
  $("#login").classList.remove("hidden"); $("#pass").value = ""; $("#user").focus();
}
function showApp() {
  $("#login").classList.add("hidden");
  $("#top").classList.remove("hidden"); $("#app").classList.remove("hidden");
  load();
  refreshUnread();
}

$("#login").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#loginErr").textContent = "";
  try {
    await api("/admin/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: $("#user").value, password: $("#pass").value }) });
    showApp();
  } catch (err) { $("#loginErr").textContent = err.message; $("#pass").select(); }
});
$("#logout").addEventListener("click", async () => {
  try { await api("/admin/api/logout", { method: "POST" }); } catch (_) {}
  showLogin();
});

function switchTab(tab) {
  state.tab = tab;
  for (const b of document.querySelectorAll("#tabs button")) b.classList.toggle("on", b.dataset.tab === tab);
  $("#recordBar").classList.toggle("hidden", tab !== "records");
  $("#peopleBar").classList.toggle("hidden", tab === "records" || tab === "notices" || tab === "reports");
  $("#reportBar").classList.toggle("hidden", tab !== "reports");
  state.report = null;
  $("#noticeForm").classList.toggle("hidden", tab !== "notices");
  $("#pq").value = "";
  load();
}
for (const b of document.querySelectorAll("#tabs button")) b.addEventListener("click", () => switchTab(b.dataset.tab));

let typing;
$("#q").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(() => { state.q = $("#q").value.trim(); state.offset = 0; load(); }, 300); });
$("#status").addEventListener("change", () => { state.status = $("#status").value; state.offset = 0; load(); });
$("#prev").addEventListener("click", () => { state.offset = Math.max(0, state.offset - PAGE); load(); });
$("#next").addEventListener("click", () => { state.offset += PAGE; load(); });
$("#pq").addEventListener("input", () => renderPeople());

function table(head, rows) {
  if (!rows.length) return el("div", { class: "empty" }, "沒有資料");
  const t = el("table", {}, el("thead", {}, el("tr", {}, ...head.map(([text, cls]) => el("th", { class: cls || "" }, text)))));
  const body = el("tbody");
  for (const cells of rows) body.append(el("tr", {}, ...cells.map(([v, cls, title]) => el("td", { class: cls || "", title: title || "" }, v))));
  t.append(body);
  return t;
}

let seq = 0;
async function load() {
  const mine = ++seq;
  const wrap = $("#wrap");
  wrap.classList.add("loading");
  try {
    if (state.tab === "records") {
      const p = new URLSearchParams({ limit: PAGE, offset: state.offset });
      for (const k of ["q", "status", "character", "ip", "owner"]) if (state[k]) p.set(k, state[k]);
      const data = await api("/admin/api/records?" + p);
      if (mine !== seq) return;
      state.total = data.total;
      renderRecords(data.rows);
    } else if (state.tab === "notices") {
      const data = await api("/admin/api/notices");
      if (mine !== seq) return;
      renderNotices(data.rows);
    } else if (state.tab === "reports") {
      if (state.report) {
        const data = await api("/admin/api/reports/" + state.report);
        if (mine !== seq) return;
        renderReport(data);
      } else {
        const data = await api("/admin/api/reports" + (state.rStatus ? "?status=" + state.rStatus : ""));
        if (mine !== seq) return;
        renderReports(data);
      }
      refreshUnread();
    } else {
      const data = await api("/admin/api/people?by=" + state.tab);
      if (mine !== seq) return;
      state.people = data.rows;
      renderPeople();
    }
  } catch (err) {
    if (mine === seq && err.message !== "login") wrap.replaceChildren(el("div", { class: "empty bad" }, err.message));
  } finally {
    if (mine === seq) wrap.classList.remove("loading");
  }
}

function renderChips() {
  const chips = $("#chips");
  chips.replaceChildren();
  for (const k of ["character", "ip", "owner"]) {
    if (!state[k]) continue;
    const text = k === "owner" ? short(state[k] === "-" ? "" : state[k]) : state[k];
    chips.append(el("span", { class: "chip" }, `${LABEL[k]}：${text}`,
      el("button", { title: "拿掉這個條件", onclick: () => { state[k] = ""; state.offset = 0; load(); } }, "×")), " ");
  }
}

function renderRecords(rows) {
  renderChips();
  const from = rows.length ? state.offset + 1 : 0;
  $("#range").textContent = `第 ${from}–${state.offset + rows.length} 筆，共 ${state.total.toLocaleString("zh-TW")} 筆`;
  $("#prev").disabled = state.offset === 0;
  $("#next").disabled = state.offset + rows.length >= state.total;
  $("#wrap").replaceChildren(table(
    [["收到"], ["角色"], ["職業"], ["Lv", "num"], ["地圖"], ["開始"], ["結束"], ["經驗", "num"], ["經驗/時", "num"],
     ["活躍(分)", "num"], ["閒置(分)", "num"], ["1.5倍(分)", "num"], ["2倍(分)", "num"], ["祈禱(分)", "num"], ["狀態"], ["IP"], ["使用者"], ["uid"]],
    rows.map((r) => [
      [when(r.received_at)], [filterLink("character", r.character)], [r.job || "—", r.job ? "" : "mute"],
      [r.level ?? "—", "num"], [r.map_name || "—", r.map_name ? "" : "mute", r.map_id],
      [when(r.start_at)], [when(r.end_at)], [num(r.cum_net), "num"],
      [num(r.active_sec > 0 ? r.cum_net * 3600 / r.active_sec : null), "num"],
      [mins(r.active_sec), "num"], [mins(r.idle_sec), "num"],
      [r.boost15_sec == null ? "—" : mins(r.boost15_sec), "num"], [r.boost2_sec == null ? "—" : mins(r.boost2_sec), "num"],
      [r.prayer_sec == null ? "—" : mins(r.prayer_sec), "num"],
      [r.status || "算", r.status ? "bad" : "mute"],
      [filterLink("ip", r.ip), "mono"], [filterLink("owner", r.owner || "", short(r.owner)), "", r.owner || ""],
      [r.uid.slice(0, 8), "mono", r.uid],
    ])));
  $("#wrap").scrollTop = 0;
}

function renderPeople() {
  const needle = $("#pq").value.trim().toLowerCase();
  const rows = state.people.filter((g) => !needle ||
    [g.key, g.job, ...g.characters, ...g.ips].some((s) => (s || "").toLowerCase().includes(needle)));
  $("#pcount").textContent = `${rows.length} / ${state.people.length}`;
  const common = (g) => [[num(g.records), "num"], [num(g.counted), "num"]];
  const seen = (g) => [[when(g.firstSeen)], [when(g.lastSeen)]];
  let view;
  if (state.tab === "owner") {
    view = table([["使用者"], ["紀錄", "num"], ["算數", "num"], ["角色"], ["IP"], ["第一次"], ["最近"]],
      rows.map((g) => [[filterLink("owner", g.key, short(g.key)), "", g.key], ...common(g),
        [joinLinks("character", g.characters), "list"], [joinLinks("ip", g.ips), "list mono"], ...seen(g)]));
  } else if (state.tab === "character") {
    view = table([["角色"], ["職業"], ["最高 Lv", "num"], ["紀錄", "num"], ["算數", "num"], ["總經驗", "num"],
      ["使用者"], ["IP"], ["第一次"], ["最近"]],
      rows.map((g) => [[filterLink("character", g.key)], [g.job || "—", g.job ? "" : "mute"], [g.level ?? "—", "num"],
        ...common(g), [num(g.exp), "num"], [joinLinks("owner", g.owners, short), "list mono"],
        [joinLinks("ip", g.ips), "list mono"], ...seen(g)]));
  } else {
    view = table([["IP"], ["紀錄", "num"], ["算數", "num"], ["角色"], ["使用者"], ["第一次"], ["最近"]],
      rows.map((g) => [[filterLink("ip", g.key), "mono"], ...common(g), [joinLinks("character", g.characters), "list"],
        [joinLinks("owner", g.owners, short), "list mono"], ...seen(g)]));
  }
  $("#wrap").replaceChildren(view);
}

let editing = null;
function resetNoticeForm() {
  editing = null;
  $("#nTitle").value = ""; $("#nBody").value = ""; $("#nErr").textContent = "";
  $("#nSave").textContent = "發布"; $("#nCancel").classList.add("hidden");
}
const postJson = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body || {}) });
$("#noticeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#nErr").textContent = "";
  const body = { title: $("#nTitle").value, body: $("#nBody").value };
  $("#nSave").disabled = true;
  try {
    await postJson(editing == null ? "/admin/api/notices" : `/admin/api/notices/${editing}`, body);
    resetNoticeForm();
    load();
  } catch (err) { if (err.message !== "login") $("#nErr").textContent = err.message; }
  finally { $("#nSave").disabled = false; }
});
$("#nCancel").addEventListener("click", resetNoticeForm);
async function noticeAction(fn) {
  try { await fn(); load(); } catch (err) { if (err.message !== "login") alert(err.message); }
}
function renderNotices(rows) {
  $("#wrap").replaceChildren(table([["發布"], ["標題"], ["內容"], ["狀態"], ["修改"], [""]],
    rows.map((n) => [
      [when(n.created_at)], [n.title], [n.body, "body"], [n.hidden ? "隱藏" : "顯示中", n.hidden ? "mute" : ""],
      [n.updated_at !== n.created_at ? when(n.updated_at) : "", "mute"],
      [el("span", {},
        el("button", { type: "button", onclick: () => {
          editing = n.id; $("#nTitle").value = n.title; $("#nBody").value = n.body; $("#nErr").textContent = "";
          $("#nSave").textContent = "儲存修改"; $("#nCancel").classList.remove("hidden"); $("#nTitle").focus();
        } }, "編輯"), " ",
        el("button", { type: "button", onclick: () => noticeAction(() => postJson(`/admin/api/notices/${n.id}`, { hidden: !n.hidden })) },
          n.hidden ? "顯示" : "隱藏"), " ",
        el("button", { type: "button", onclick: () => {
          if (confirm(`刪掉「${n.title}」？`)) noticeAction(() => postJson(`/admin/api/notices/${n.id}/delete`));
        } }, "刪除"))],
    ])));
}

// ---------------------------------------------------------------- 回報
const STATUS = { sent: "已送出", working: "處理中", done: "處理完畢" };
const fileUrl = (code, name) => `/admin/api/reports/${code}/files/${encodeURIComponent(name)}`;
function statusTag(s) { return el("span", { class: "st " + s }, STATUS[s] || s); }
function summary(r) {
  return r.note ? r.note.replace(/\s+/g, " ") : `（沒有描述）${r.character || "--"}｜${r.mapName || "--"}`;
}

async function refreshUnread() {
  try {
    const n = (await api("/admin/api/unread")).reports;
    const b = $("#rBadge");
    b.textContent = n > 99 ? "99+" : String(n);
    b.classList.toggle("hidden", !n);
  } catch (_) { /* 沒登入或連不上就不顯示 */ }
}
setInterval(() => { if (!$("#top").classList.contains("hidden")) refreshUnread(); }, 60000);

$("#rStatus").addEventListener("change", () => { state.rStatus = $("#rStatus").value; load(); });
$("#rBack").addEventListener("click", () => { state.report = null; load(); });

function renderReports(data) {
  $("#rBack").classList.add("hidden"); $("#rStatus").classList.remove("hidden");
  $("#rcount").textContent = `${data.rows.length} 則${data.unread ? `，${data.unread} 則有新東西` : ""}`;
  if (!data.rows.length) { $("#wrap").replaceChildren(el("div", { class: "empty" }, "沒有回報")); return; }
  const t = el("table", {}, el("thead", {}, el("tr", {},
    ...["", "狀態", "回報時間", "編號", "角色", "地圖", "內容", "對話", "最後訊息", "版本"].map((h) => el("th", {}, h)))));
  const body = el("tbody");
  for (const r of data.rows) {
    body.append(el("tr", { class: "click" + (r.unread ? " unread" : ""), title: "打開這則回報",
      onclick: () => { state.report = r.code; load(); } },
      el("td", {}, r.unread ? el("span", { class: "dot", title: "有沒看過的東西" }) : ""),
      el("td", {}, statusTag(r.status)), el("td", {}, when(r.at)), el("td", { class: "mono" }, "#" + r.code),
      el("td", {}, r.character || "—"), el("td", {}, r.mapName || "—"),
      el("td", { class: "clip" + (r.note ? "" : " mute"), title: r.note || "" }, summary(r)),
      el("td", { class: "num" }, r.messages || ""), el("td", {}, when(r.lastAt)), el("td", { class: "mute" }, r.version)));
  }
  t.append(body);
  $("#wrap").replaceChildren(t);
  $("#wrap").scrollTop = 0;
}

function pics(code, names, small) {
  if (!names.length) return null;
  return el("div", { class: "pics" + (small ? " small" : "") }, ...names.map((n) =>
    el("a", { href: fileUrl(code, n), target: "_blank", rel: "noopener", title: n }, el("img", { src: fileUrl(code, n), alt: n, loading: "lazy" }))));
}

// 圖片轉成 JPEG：最長邊 2560，太大就降品質再縮小（跟網頁附圖同一套）
async function toJpeg(file) {
  const bmp = await createImageBitmap(file);
  const cvs = document.createElement("canvas");
  let scale = Math.min(1, 2560 / Math.max(bmp.width, bmp.height));
  for (let round = 0; ; round++) {
    cvs.width = Math.max(1, Math.round(bmp.width * scale));
    cvs.height = Math.max(1, Math.round(bmp.height * scale));
    const g = cvs.getContext("2d");
    g.fillStyle = "#fff"; g.fillRect(0, 0, cvs.width, cvs.height); g.drawImage(bmp, 0, 0, cvs.width, cvs.height);
    for (const q of [0.88, 0.75]) {
      const url = cvs.toDataURL("image/jpeg", q);
      if (url.length * 0.75 <= 1024 * 1024 || round >= 8) { bmp.close(); return url; }
    }
    scale *= 0.75;
  }
}

function renderReport(r) {
  $("#rBack").classList.remove("hidden"); $("#rStatus").classList.add("hidden");
  $("#rcount").textContent = "";
  const user = r.files.filter((n) => /^(frame|attach-\d)\.jpg$/.test(n));
  const crops = r.files.filter((n) => /\.(png|jpg)$/.test(n) && !/^(frame|attach-\d|m\d+-\d)\.jpg$/.test(n));
  const sel = el("select", {}, ...Object.entries(STATUS).map(([k, v]) => {
    const o = el("option", { value: k }, v); if (k === r.status) o.selected = true; return o; }));
  const fixed = el("input", { placeholder: "修正版本，例如 0.59.5（處理完畢才填）", size: "30" });
  fixed.value = r.fixedIn || "";
  const sErr = el("span", { class: "err" });
  const syncFixed = () => { fixed.disabled = sel.value !== "done"; };
  sel.addEventListener("change", syncFixed); syncFixed();
  const save = el("button", { class: "primary", type: "button", onclick: async () => {
    sErr.textContent = ""; save.disabled = true;
    try { await postJson(`/admin/api/reports/${r.code}/status`, { status: sel.value, fixedIn: sel.value === "done" ? fixed.value : "" }); load(); }
    catch (err) { if (err.message !== "login") sErr.textContent = err.message; }
    finally { save.disabled = false; }
  } }, "更新狀態");

  const thread = el("div", { class: "thread" });
  if (!r.messages.length) thread.append(el("div", { class: "mute" }, "還沒有對話"));
  for (const m of r.messages) {
    const who = { user: "回報者", dev: "開發者（我）", system: "" }[m.author];
    thread.append(el("div", { class: "msg " + m.author + (m.author === "user" && m.id > r.seen ? " new" : "") },
      m.author === "system" ? null : el("div", { class: "who" }, `${who}・${when(m.at)}`),
      m.body ? el("div", { class: "text" }, m.author === "system" ? `${m.body}（${when(m.at)}）` : m.body) : null,
      pics(r.code, m.files)));
  }

  let images = [];
  const text = el("textarea", { maxlength: "1000", placeholder: "回覆回報者（最多 1000 字）" });
  const file = el("input", { type: "file", accept: "image/*", multiple: "" });
  const rErr = el("span", { class: "err" });
  const send = el("button", { class: "primary", type: "submit" }, "送出回覆");
  file.addEventListener("change", async () => {
    rErr.textContent = "";
    const list = [...file.files].slice(0, 3);
    if (file.files.length > 3) rErr.textContent = "最多 3 張，多的沒有加進來";
    send.disabled = true;
    try { images = await Promise.all(list.map(toJpeg)); } catch (_) { rErr.textContent = "有圖讀不到"; images = []; }
    finally { send.disabled = false; }
  });
  const form = el("form", { id: "rForm" }, text, el("div", { class: "bar" }, file, send, rErr));
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    rErr.textContent = ""; send.disabled = true;
    try {
      await postJson(`/admin/api/reports/${r.code}/reply`, { body: text.value, attachments: images.length ? images : undefined });
      load();
    } catch (err) { if (err.message !== "login") rErr.textContent = err.message; send.disabled = false; }
  });

  $("#wrap").replaceChildren(el("div", { class: "detail" },
    el("h2", {}, `回報 #${r.code}`),
    el("div", { class: "meta" }, statusTag(r.status), el("span", {}, when(r.at)), el("span", {}, `v${r.version}`),
      el("span", {}, `${r.character || "--"}｜${r.mapName || "--"}`),
      el("span", { class: "mono", title: r.reporter }, r.reporter.startsWith("ip:") ? r.reporter : "使用者 " + r.reporter.slice(0, 10)),
      (r.characters || []).length ? el("span", { title: "這個金鑰上傳過紀錄的角色" }, r.characters.join("、")) : null),
    el("div", { class: "note" + (r.note ? "" : " mute") }, r.note || "（沒有描述）"),
    pics(r.code, user),
    crops.length ? el("div", {}, el("div", { class: "mute" }, "辨識裁切圖"), pics(r.code, crops, true)) : null,
    el("details", {}, el("summary", {}, "引擎狀態（state.json）"), el("pre", { class: "mono" }, r.state || "（沒有）")),
    el("details", {}, el("summary", {}, "描述與 log（report.txt）"), el("pre", { class: "mono" }, r.text || "（沒有）")),
    el("div", { class: "bar" }, el("b", {}, "狀態"), sel, fixed, save, sErr),
    el("b", {}, "對話"), thread, form));
  $("#wrap").scrollTop = 0;
}

api("/admin/api/me").then(showApp, (err) => { if (err.message !== "login") showLogin(); });
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "PrisonDiary"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 15          # 連上來不講話的連線 15 秒就斷，免得佔著執行緒

    store: Store
    limiter: RateLimiter
    admin: AdminSessions
    events: EventFeed
    zakum: ZakumRooms
    discord = staticmethod(discord_webhook)     # 測試換成假的

    # ------------------------------------------------------------ 回應
    def _send(self, status: int, body: bytes = b"", ctype: str = "application/json; charset=utf-8",
              headers: dict | None = None) -> None:
        self.send_response(status)
        # 網頁在 GitHub Pages、後端在別的網域，瀏覽器要看到這些標頭才肯送；公開的路徑沒有帳號與 cookie，開放給所有來源沒有風險。
        # 後臺不開放：只有後端自己的網域能讀
        if not self.path.startswith("/admin"):
            self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: object) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def _drain(self, cap: int = MAX_REPORT_BODY) -> None:
        """回錯誤前把沒讀的內容讀掉（最多 cap）：沒讀完就關連線，Windows 會送 RST，對方常常收不到回應。"""
        try:
            left = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return
        if not 0 < left <= cap:
            return
        try:
            while left > 0:
                chunk = self.rfile.read(min(left, 64 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _error(self, status: int, message: str) -> None:
        # 出錯就不保留連線：請求的內容可能還沒讀完，留著會把下一個請求讀歪
        self.close_connection = True
        self._json(status, {"error": message})

    def log_request(self, code="-", size="-") -> None:
        # 正常的請求不寫 log（journal 也在 SD 卡上），只留出錯的
        if isinstance(code, int) and code < 400:
            return
        super().log_request(code, size)

    def _guard(self) -> str | None:
        ip = client_ip(self.client_address[0], self.headers)
        if not self.limiter.allow(ip):
            self._drain(MAX_BODY)
            self._error(429, "請求太頻繁，稍後再試")
            return None
        return ip

    # ------------------------------------------------------------ 路由
    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self._guard() is None:
            return
        url = urlsplit(self.path)
        if url.path == "/":
            # 排行榜的畫面在網站上；直接開後端網址的人帶過去
            self.send_response(302)
            self.send_header("Location", SITE + "#rank")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif url.path in ("/admin", "/admin/"):
            self._admin_page()
        elif url.path.startswith("/admin/api/"):
            self._admin_get(url)
        elif url.path == "/api/notices":
            self._json(200, {"notices": self.store.notices()})
        elif url.path == "/api/events":
            data = self.events.get()
            if data is None:
                self._error(503, "讀不到官網的活動資料")
            else:
                self._json(200, data)
        elif url.path == "/api/health":
            self._json(200, {"ok": True, "records": self.store.count(), "counted": self.store.count(counted=True)})
        elif url.path == "/api/leaderboard":
            query = parse_qs(url.query)
            try:
                days = int(query["days"][0]) if "days" in query else None
                limit = int(query["limit"][0]) if "limit" in query else 50
            except ValueError:
                self._error(400, "days 與 limit 要是整數")
                return
            period = query["period"][0] if "period" in query else None
            if (days is not None and not 1 <= days <= 3650) or not 1 <= limit <= MAX_LIMIT:
                self._error(400, "days 或 limit 超出範圍")
                return
            if period is not None and period not in PERIODS:
                self._error(400, "period 只能是 week 或 month")
                return
            self._json(200, self.store.boards(days, limit, period=period))
        elif url.path == "/api/runway":
            self._json(200, self.store.runway())
        elif url.path == "/api/training":
            query = parse_qs(url.query)
            try:
                days = int(query["days"][0]) if "days" in query else None
                limit = int(query["limit"][0]) if "limit" in query else 100
                level = int(query["level"][0]) if "level" in query else None
            except ValueError:
                self._error(400, "days、level 與 limit 要是整數")
                return
            job = query["job"][0].strip() if "job" in query else None
            if ((days is not None and not 1 <= days <= 3650) or not 1 <= limit <= MAX_LIMIT
                    or (level is not None and not 1 <= level <= 300) or (job is not None and len(job) > 24)):
                self._error(400, "days、level、limit 或 job 超出範圍")
                return
            period = query["period"][0] if "period" in query else None
            if period is not None and period not in PERIODS:
                self._error(400, "period 只能是 week 或 month")
                return
            self._json(200, self.store.training(days, job or None, level, limit, period=period))
        else:
            self._error(404, "沒有這個路徑")

    do_HEAD = do_GET

    def do_POST(self) -> None:
        ip = self._guard()
        if ip is None:
            return
        path = urlsplit(self.path).path
        if path.startswith("/admin/"):
            self._admin_post(path, ip)
            return
        if path not in ("/api/records", "/api/records/delete", "/api/records/rename", "/api/key/merge",
                        "/api/looks", "/api/looks/mine",
                        "/api/glyphs", "/api/snapshots", "/api/reports", "/api/reports/mine",
                        "/api/reports/thread", "/api/reports/reply", "/api/reports/file",
                        "/api/zakum/sync", "/api/zakum/join", "/api/zakum/leave", "/api/zakum/reset"):
            self._drain(MAX_BODY)
            self._error(404, "沒有這個路徑")
            return
        limit = {"/api/snapshots": MAX_SNAP_BODY, "/api/reports": MAX_REPORT_BODY,
                 "/api/reports/reply": MAX_MESSAGE_BODY}.get(path, MAX_BODY)
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self._error(411, "要有 Content-Length")
            return
        if not 0 < length <= limit:
            self._drain()
            self._error(413, "內容太大")
            return
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            self._error(400, "不是合法的 JSON")
            return
        if path == "/api/records/delete":
            # 舊版網頁刪紀錄時叫的。現在收下的紀錄不刪，回 204 讓它把待刪清單清掉、繼續上傳
            self._send(204)
            return
        if not isinstance(data, dict):
            self._error(400, "內容要是一個物件")
            return
        # 金鑰：上傳紀錄與回報字形可以不帶（舊版網頁、存不了金鑰的瀏覽器），帶了就要是對的；造型的兩個路徑一定要帶
        owner = owner_of(data.get("key"))
        if owner is None and (data.get("key") is not None
                              or path not in ("/api/records", "/api/glyphs", "/api/snapshots", "/api/reports")):
            self._error(400, "key 沒給或格式不對")
            return
        if path.startswith("/api/zakum/"):
            self._zakum(path, data, owner)
            return
        if path == "/api/records":
            records = data.get("records")
            if not isinstance(records, list) or not 0 < len(records) <= MAX_BATCH:
                self._error(400, f"records 要是 1 到 {MAX_BATCH} 筆的陣列")
                return
            try:
                accepted, rejected, uncounted = self.store.add(records, ip, owner=owner)
            except Full as err:
                self._error(507, str(err))
                return
            self._json(200, {"accepted": accepted, "rejected": rejected, "uncounted": uncounted})
        elif path == "/api/glyphs":
            glyphs = data.get("glyphs")
            if not isinstance(glyphs, list) or not 0 < len(glyphs) <= MAX_GLYPHS:
                self._error(400, f"glyphs 要是 1 到 {MAX_GLYPHS} 個的陣列")
                return
            try:
                accepted, rejected = self.store.add_glyphs(glyphs, ip, owner=owner)
            except Full as err:
                self._error(507, str(err))
                return
            self._json(200, {"accepted": accepted, "rejected": rejected})
        elif path in ("/api/snapshots", "/api/reports"):
            report = path == "/api/reports"
            try:
                snap = validate_snapshot(data, report=report)
            except Invalid as err:
                self._error(400, str(err))
                return
            try:
                code = self.store.add_snapshot(snap, owner or f"ip:{ip}", ip)
            except Busy as err:
                self._error(429, str(err))
                return
            except Full as err:
                self._error(507, str(err))
                return
            if not report:
                self._json(200, {"code": code})
                return
            url = self.discord()
            if url:
                threading.Thread(target=relay_to_discord, args=(url, code, snap, data["state"]), daemon=True).start()
            self._json(200, {"code": code, "relayed": bool(url)})
        elif path.startswith("/api/reports/"):
            self._my_report(path, data, owner, ip)
        elif path == "/api/records/rename":
            try:
                sources, target = validate_rename(data)
            except Invalid as err:
                self._error(400, str(err))
                return
            try:
                renamed = self.store.rename(owner, sources, target)
            except Taken as err:
                self._error(409, str(err))
                return
            self._json(200, {"renamed": renamed})
        elif path == "/api/key/merge":
            into = owner_of(data.get("into"))
            if into is None or into == owner:
                self._error(400, "into 沒給、格式不對，或跟 key 一樣")
                return
            self._json(200, {"moved": self.store.merge_owner(owner, into)})
        elif path == "/api/looks/mine":
            self._json(200, {"characters": self.store.my_looks(owner)})
        else:
            try:
                character = _text(data, "character", 24, required=True)
                look = None if data.get("look") is None else validate_look(data["look"])
            except Invalid as err:
                self._error(400, str(err))
                return
            try:
                done = self.store.set_look(owner, character, look, ip)
            except Full as err:
                self._error(507, str(err))
                return
            if not done:
                self._error(403, "這個瀏覽器沒有上傳過這個角色的紀錄")
                return
            self._json(200, {"ok": True})

    def _my_report(self, path: str, data: dict, owner: str, ip: str) -> None:
        """「我的回報」：列表、打開一則（記成看過）、補充說明、拿畫面與圖。只看得到這把金鑰送的回報。"""
        if path == "/api/reports/mine":
            self._json(200, self.store.my_reports(owner))
            return
        code = data.get("code")
        if not isinstance(code, str) or not REPORT_CODE.match(code):
            self._error(400, "code 格式不對")
            return
        if path == "/api/reports/thread":
            thread = self.store.report_thread(code, owner)
            if thread is None:
                self._error(404, "沒有這則回報")
                return
            self._json(200, thread)
        elif path == "/api/reports/file":
            name = data.get("name")
            blob = self.store.report_file(code, name, owner) if isinstance(name, str) else None
            if blob is None:
                self._error(404, "沒有這個檔案")
                return
            self._send(200, blob, "image/jpeg")
        else:
            try:
                body, images = validate_message(data)
            except Invalid as err:
                self._error(400, str(err))
                return
            try:
                message = self.store.add_message(code, "user", body, images, ip, owner=owner)
            except Busy as err:
                self._error(429, str(err))
                return
            except Full as err:
                self._error(507, str(err))
                return
            if message is None:
                self._error(404, "沒有這則回報")
                return
            url = self.discord()
            if url:
                threading.Thread(target=relay_reply_to_discord, args=(url, code, body, images), daemon=True).start()
            self._json(200, {"message": message})

    # ------------------------------------------------------------ 後臺
    def _admin_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            morsel = SimpleCookie(raw).get(ADMIN_COOKIE)
        except CookieError:
            return None
        return morsel.value if morsel else None

    def _admin_cookie(self, token: str, max_age: int) -> dict:
        return {"Set-Cookie": f"{ADMIN_COOKIE}={token}; Path=/admin; Max-Age={max_age};"
                              " HttpOnly; Secure; SameSite=Strict"}

    def _admin_page(self) -> None:
        nonce = secrets.token_urlsafe(16)
        body = ADMIN_PAGE.replace("{{nonce}}", nonce).encode("utf-8")
        self._send(200, body, "text/html; charset=utf-8", headers={
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}';"
                                       " img-src 'self' blob:;"
                                       " connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex",
        })

    def _admin_get(self, url) -> None:
        if not self.admin.valid(self._admin_token()):
            self._error(401, "要先登入")
            return
        query = parse_qs(url.query)

        def arg(name: str) -> str:
            return query[name][0].strip() if name in query else ""

        if url.path == "/admin/api/me":
            self._json(200, {"ok": True})
        elif url.path == "/admin/api/records":
            try:
                limit = int(arg("limit") or 100)
                offset = int(arg("offset") or 0)
            except ValueError:
                self._error(400, "limit 與 offset 要是整數")
                return
            status = arg("status")
            if not 1 <= limit <= ADMIN_PAGE_LIMIT or offset < 0 or status not in ("", "counted", "uncounted"):
                self._error(400, "limit、offset 或 status 超出範圍")
                return
            self._json(200, self.store.admin_records(
                q=arg("q")[:64], character=arg("character")[:24], ip=arg("ip")[:64], owner=arg("owner")[:64],
                status=status, limit=limit, offset=offset))
        elif url.path == "/admin/api/people":
            by = arg("by")
            if by not in ("owner", "character", "ip"):
                self._error(400, "by 要是 owner、character 或 ip")
                return
            self._json(200, {"by": by, "rows": self.store.admin_people(by)})
        elif url.path == "/admin/api/notices":
            self._json(200, {"rows": self.store.notices(everything=True)})
        elif url.path == "/admin/api/unread":
            self._json(200, {"reports": self.store.admin_unread()})
        elif url.path == "/admin/api/reports":
            status = arg("status")
            if status and status not in REPORT_STATUSES:
                self._error(400, "status 不對")
                return
            self._json(200, self.store.admin_reports(status))
        elif (match := REPORT_ADMIN_PATH.match(url.path)) and (match.group(2), bool(match.group(3))) in (
                (None, False), ("files", True)):
            code, file = match.group(1), match.group(3)
            if file is None:
                thread = self.store.report_thread(code, admin=True)
                if thread is None:
                    self._error(404, "沒有這則回報")
                    return
                self._json(200, thread)
                return
            blob = self.store.report_file(code, file)
            if blob is None:
                self._error(404, "沒有這個檔案")
                return
            ctype = {"jpg": "image/jpeg", "png": "image/png", "json": "application/json; charset=utf-8",
                     "txt": "text/plain; charset=utf-8"}.get(file.rsplit(".", 1)[-1], "application/octet-stream")
            self._send(200, blob, ctype)
        else:
            self._error(404, "沒有這個路徑")

    def _admin_post(self, path: str, ip: str) -> None:
        notice = NOTICE_PATH.match(path)
        report = REPORT_ADMIN_PATH.match(path)
        if report and (report.group(2) not in ("status", "reply") or report.group(3)):
            report = None
        if path not in ("/admin/api/login", "/admin/api/logout") and not notice and not report:
            self._drain(MAX_BODY)
            self._error(404, "沒有這個路徑")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._error(411, "要有 Content-Length")
            return
        cap = MAX_MESSAGE_BODY if report and report.group(2) == "reply" else ADMIN_MAX_BODY
        if not 0 <= length <= cap:
            self._drain(MAX_MESSAGE_BODY)
            self._error(413, "內容太大")
            return
        if report and not self.admin.valid(self._admin_token()):
            self._drain(cap)
            self._error(401, "要先登入")
            return
        raw = self.rfile.read(length) if length else b""
        if notice:
            self._admin_notice(notice, raw)
            return
        if report:
            self._admin_report(report.group(1), report.group(2), raw, ip)
            return
        if path == "/admin/api/logout":
            self.admin.close(self._admin_token())
            self._send(204, headers=self._admin_cookie("", 0))
            return
        if self.admin.locked(ip):
            self._error(429, "登入失敗太多次，15 分鐘後再試")
            return
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            data = None
        username = data.get("username") if isinstance(data, dict) else None
        password = data.get("password") if isinstance(data, dict) else None
        if not isinstance(username, str) or not isinstance(password, str):
            self._error(400, "要有 username 與 password")
            return
        if not self.store.check_admin(username, password):
            self.admin.fail(ip)
            print(f"後臺登入失敗：{ip}", file=sys.stderr, flush=True)
            self._error(401, "帳號或密碼不對")
            return
        token = self.admin.open()
        self._send(200, b'{"ok":true}', headers=self._admin_cookie(token, ADMIN_SESSION_SEC))

    def _admin_report(self, code: str, action: str, raw: bytes, ip: str) -> None:
        """開發者改一則回報的狀態，或在底下回覆。"""
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            self._error(400, "不是合法的 JSON")
            return
        if not isinstance(data, dict):
            self._error(400, "內容要是一個物件")
            return
        try:
            if action == "status":
                fixed_in = data.get("fixedIn") or ""
                if not isinstance(fixed_in, str):
                    raise Invalid("fixedIn 要是文字")
                message = self.store.set_report_status(code, data.get("status"), fixed_in.strip().lstrip("vV"))
            else:
                body, images = validate_message(data)
                message = self.store.add_message(code, "dev", body, images, ip)
        except Invalid as err:
            self._error(400, str(err))
            return
        except Full as err:
            self._error(507, str(err))
            return
        if message is None:
            self._error(404, "沒有這則回報")
            return
        self._json(200, {"message": message or None})

    def _zakum(self, path: str, data: dict, owner: str) -> None:
        """炎魔前置任務的局外組隊：同步自己的進度、加入別人的房間、離開房間；都回傳房間現況。"""
        try:
            if path == "/api/zakum/sync":
                view = self.zakum.sync(owner, data)
            elif path == "/api/zakum/join":
                view = self.zakum.join(owner, data.get("code"))
            elif path == "/api/zakum/reset":
                view = self.zakum.reset(owner)
            else:
                view = self.zakum.leave(owner)
        except Invalid as err:
            self._error(400, str(err))
            return
        except LookupError as err:
            self._error(404, str(err.args[0]))
            return
        except Taken as err:
            self._error(409, str(err))
            return
        except Full as err:
            self._error(503, str(err))
            return
        self._json(200, view)

    def _admin_notice(self, match: re.Match, raw: bytes) -> None:
        if not self.admin.valid(self._admin_token()):
            self._error(401, "要先登入")
            return
        notice_id, action = match.group(1), match.group(2)
        if action == "/delete":
            if self.store.delete_notice(int(notice_id)):
                self._send(204)
            else:
                self._error(404, "沒有這則公告")
            return
        try:
            data = json.loads(raw)
            notice = validate_notice(data, partial=notice_id is not None)
        except (ValueError, UnicodeDecodeError) as err:
            self._error(400, str(err) if isinstance(err, Invalid) else "不是合法的 JSON")
            return
        if notice_id is None:
            self._json(200, {"id": self.store.add_notice(notice)})
        elif self.store.update_notice(int(notice_id), notice):
            self._json(200, {"ok": True})
        else:
            self._error(404, "沒有這則公告")

    def do_DELETE(self) -> None:
        if self._guard() is None:
            return
        prefix = "/api/records/"
        path = urlsplit(self.path).path
        uid = path[len(prefix):] if path.startswith(prefix) else ""
        if not UID.match(uid):
            self._error(404, "沒有這個路徑")
            return
        # 同上：舊版網頁的單筆刪除，不刪，照樣回 204
        self._send(204)


NOTICE_PATH = re.compile(r"/admin/api/notices(?:/([0-9]{1,9})(/delete)?)?\Z")
REPORT_ADMIN_PATH = re.compile(r"/admin/api/reports/([A-HJ-NP-Z2-9]{6})(?:/(status|reply|files)(?:/([A-Za-z0-9._-]{1,40}))?)?\Z")


class Server(ThreadingHTTPServer):
    daemon_threads = True


def make_server(host: str, port: int, store: Store, limiter: RateLimiter | None = None,
                admin: AdminSessions | None = None, events: EventFeed | None = None,
                zakum: ZakumRooms | None = None) -> Server:
    handler = type("BoundHandler", (Handler,), {"store": store, "limiter": limiter or RateLimiter(),
                                                "admin": admin or AdminSessions(), "events": events or EventFeed(),
                                                "zakum": zakum or ZakumRooms()})
    return Server((host, port), handler)


def set_admin_interactive(store: Store, username: str) -> None:
    """--set-admin：問密碼（直接按 Enter 就產生一組隨機的並印出來），存進資料檔。"""
    password = getpass.getpass("後臺密碼（直接按 Enter 產生隨機密碼）：")
    if password:
        if getpass.getpass("再輸入一次：") != password:
            raise SystemExit("兩次輸入的密碼不一樣，沒有存")
    else:
        password = secrets.token_urlsafe(12)
        print(f"產生的密碼：{password}　（只顯示這一次，請記下來）")
    store.set_admin(username, password)
    print(f"後臺帳號已設定為 {username.strip()}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="服刑日誌後端：收修練紀錄、算排行榜")
    parser.add_argument("--host", default="127.0.0.1", help="監聽位址；要讓區網連就給 0.0.0.0（預設只給本機）")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--db", default=str(Path(__file__).resolve().parent / "data" / "records.db"))
    parser.add_argument("--names", default=str(NAMES_PATH), help="合法職業與地圖清單（scripts/export_server_names.py 產生）")
    parser.add_argument("--set-admin", metavar="帳號",
                        help="設定後臺的帳號密碼（密碼會另外問），存進資料檔後就結束，不啟動服務")
    args = parser.parse_args(argv)
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    store = Store(args.db, names=Names.load(args.names))
    if args.set_admin is not None:
        try:
            set_admin_interactive(store, args.set_admin)
        except ValueError as err:
            raise SystemExit(str(err)) from None
        finally:
            store.close()
        return 0
    events = EventFeed()
    server = make_server(args.host, args.port, store, events=events)
    threading.Thread(target=events.run, name="events", daemon=True).start()
    print(f"Discord 轉發：{'有設' if discord_webhook() else '沒設'}", flush=True)
    print(f"後臺帳號：{'有設' if store.has_admin() else '沒設（用 --set-admin 設定）'}", flush=True)
    print(f"listening on http://{args.host}:{args.port}  db={args.db}  records={store.count()} counted={store.count(counted=True)}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
