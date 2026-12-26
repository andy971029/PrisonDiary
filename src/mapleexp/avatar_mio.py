"""把 maplestory.io 的時裝資料轉成紙娃娃的格式（:mod:`mapleexp.avatar`），補客戶端沒有的時裝、髮型、臉型。

io 的 ``/api/<地區>/<版本>/item/<ID>`` 回傳 ``frameBooks``：動作 → ``frames`` → 每格的 ``effects``（部位名 →
``image`` 是 base64 的 PNG、``origin``、``mapOffset`` 是骨架點、``position`` 是圖層名稱），跟客戶端的
``<動作>/<格>/<部位>`` 是同一套東西，連結已經幫忙展開了。時裝武器另外有 ``frameBooksPerWeaponType``（武器類型 → 動作）。
io 沒有 ``Effect/ItemEff`` 的特效圖，圖只放在特效裡的時裝（每格都是 1×1 的空圖）轉不出來，跳過。

這裡只整理結構；圖的解碼、拼圖集在 ``scripts/import_avatar_mio.py``。
"""

from __future__ import annotations

import base64
import hashlib
import re
from typing import Any

from mapleexp import avatar

_TINY = 2   # 寬高都不超過這個的圖當成空圖（真正的圖在 ItemEff）


class Parts:
    """一件東西用到的部位。io 把連結展開了，不同格常是同一張圖：用 (圖的雜湊, 錨點, 圖層, 骨架點) 判斷，只留一筆。``rows`` 每筆是 ``{"png": bytes, "origin": [x, y], "z": 名稱, "map": {...}}``。"""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.index: dict[tuple, int] = {}

    def add(self, layer: dict) -> int | None:
        image = layer.get("image")
        origin = layer.get("origin") or {}
        if not isinstance(image, str) or not image:
            return None
        # isEmpty 只是 (0, 0) 的意思，點本身還是要（brow 常常就是 0, 0）
        mapping = {k: [int(v.get("x", 0)), int(v.get("y", 0))] for k, v in (layer.get("mapOffset") or {}).items() if isinstance(v, dict)}
        row = {"origin": [int(origin.get("x", 0)), int(origin.get("y", 0))], "z": avatar.clean_z(layer.get("position")), "map": mapping}
        key = (hashlib.sha1(image.encode("ascii")).hexdigest(), *row["origin"], row["z"], tuple(sorted((k, *v) for k, v in mapping.items())))
        if key not in self.index:
            self.index[key] = len(self.rows)
            self.rows.append({**row, "png": base64.b64decode(image)})
        return self.index[key]


def _action(book: Any, parts: Parts, limit: int | None = None) -> list[list[int]]:
    frames = book.get("frames") if isinstance(book, dict) else None
    rows = []
    for frame in (frames or [])[:limit]:
        effects = frame.get("effects") if isinstance(frame, dict) else None
        used = [i for layer in (effects or {}).values() if isinstance(layer, dict) and (i := parts.add(layer)) is not None]
        rows.append(used)
    return rows if any(rows) else []


def collect_actions(books: dict, parts: Parts, actions: tuple[str, ...] = avatar.ACTIONS) -> dict[str, list[list[int]]]:
    out = {}
    for name in actions:
        rows = _action(books.get(name), parts)
        if rows:
            out[name] = rows
    return out


def collect_default(books: dict, parts: Parts, key: str = "default") -> dict[str, list[list[int]]]:
    """臉、臉飾這種只有一張的：跟客戶端一樣輸出成一格的 ``default``；部分新臉型 io 的 ``default`` 是空的，改取 ``blink`` 第一格（睜眼）。"""
    rows = _action(books.get(key), parts, limit=1)
    return {"default": rows} if rows else {}


def convert(item: dict) -> tuple[dict, Parts] | None:
    """io 的一件 → ``(資料, 部位)``；資料是紙娃娃的 ``a``／``w``（還沒有 ``p``，拼完圖集再補）。轉不出圖的回傳 None。"""
    parts = Parts()
    books = item.get("frameBooks") or {}
    group = item.get("equipGroup")
    per_type = item.get("frameBooksPerWeaponType")
    if group == "Weapon" and isinstance(per_type, dict) and per_type:
        # io 是現在的台版，還畫了後來新職業的武器類型（21～28、36、52～59…）：只收這一版遊戲有的類型，其他的圖也不存
        known = {str(t) for t in avatar.WEAPON_TYPES}
        weapons = {str(k): a for k, v in sorted(per_type.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0)
                   if str(k) in known and isinstance(v, dict) and (a := collect_actions(v, parts))}
        data: dict = {"w": weapons} if weapons else {}
    elif group == "Face":
        data = {"a": collect_default(books, parts) or collect_default(books, parts, "blink")}
    else:
        data = {"a": collect_actions(books, parts) or collect_default(books, parts)}
    if not parts.rows or not any(data.values()):
        return None
    return data, parts


def is_blank(sizes: list[tuple[int, int]]) -> bool:
    """每張圖都是 1×1 這種空圖：真正的圖在 io 沒有的 ItemEff。"""
    return all(w <= _TINY and h <= _TINY for w, h in sizes)


def vslot(item: dict) -> str | None:
    slots = (item.get("metaInfo") or {}).get("vslots")
    return "".join(s for s in slots if isinstance(s, str)) if isinstance(slots, list) and slots else None


def icon_png(item: dict) -> bytes | None:
    meta = item.get("metaInfo") or {}
    raw = meta.get("iconRaw") or meta.get("icon")
    return base64.b64decode(raw) if isinstance(raw, str) and raw else None


def weapon_entry(groups: list[str], link: dict[str, int]) -> tuple[list[int], dict[str, int]]:
    """時裝武器能當的類型。io 沒有 ``exceptLinkCashWeaponData``，一律照連結表借圖（客戶端的時裝武器大多也是）。"""
    tree = {g: {"stand1": {}} for g in groups}
    return avatar.weapon_types(tree, link)


def merge_styles(styles: list[dict], extra: dict[int, str], key, color) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """把 io 的髮型／臉型 ``{ID: 名稱}`` 併進客戶端的款式表（就地改 *styles*）。

    同一款（*key* 相同）的就加顏色，客戶端已有的顏色不動；新的款式接在後面，``ic`` 先放 None，叫用端排好縮圖再填。
    回傳 ``(加到舊款的 [(款式序號, ID)], 新款的 [(款式序號, ID)])``。"""
    where = {}
    for index, style in enumerate(styles):
        for item in style["c"].values():
            where.setdefault(key(int(item)), index)
    added, fresh = [], []
    for item in sorted(extra):
        k, c = key(item), str(color(item))
        if k in where:
            style = styles[where[k]]
            if c in style["c"]:
                continue
            style["c"][c] = item
            style["c"] = dict(sorted(style["c"].items(), key=lambda kv: int(kv[0])))
            (fresh if style.get("ic") is None else added).append((where[k], item))
        else:
            where[k] = len(styles)
            styles.append({"n": extra[item], "c": {c: item}, "ic": None})
            fresh.append((where[k], item))
    return added, fresh


_FACE_COLOR_PREFIX = re.compile(r"^[^色]{1,3}色(?:眼睛|瞳)?")
_FACE_COLOR_SUFFIX = re.compile(r"\s*[（(][^()（）]{0,5}色[^()（）]{0,3}[)）]?\s*$")


def face_style_name(name: str) -> str:
    """io 的臉型名稱帶顏色（``黑色很搶眼臉型``、``黑色瞳得意臉型``、``朦朧眼神整形(黑色瞳)``）：拿掉，同一款各色才是同一個名字。"""
    cleaned = _FACE_COLOR_SUFFIX.sub("", name.strip())
    return _FACE_COLOR_PREFIX.sub("", cleaned, count=1).strip() or cleaned or name.strip()


# ---------- 特效（ItemEff）----------
# 圖只做在特效裡的時裝（翅膀、光環、耳朵…），io 把特效放在 ``itemEffects.entries.effect``：一串沒有名字的段，每段是一個動作的格
# （圖、錨點，有些有每格毫秒），沒有 pos（對眉心或腳底）與 z（前後）。拿客戶端也有特效的 50 件比對過：
# 段照動作名稱的字母順序排（名稱除了紙娃娃的動作還有 ladder2、rope2），連到別的動作的段 io 會省略，所以段數少的
# 不一定是從頭照字母排。常見的段數各有固定的組合，用「哪幾段的圖一樣」分辨（梯子、繩子是背面，各段一樣；趴下兩段一樣）。
# 對不上的只用正面那段（default），每個動作都用它。

EFFECT_NAMES = sorted({*avatar.EFFECT_ACTIONS, "ladder2", "rope2"})
_ALL = sorted(avatar.EFFECT_ACTIONS)

# 段數 → [(名稱, 要一樣的段, 要不一樣的段)]，照順序試，第一個符合的算數
_TEMPLATES: dict[int, list[tuple[list[str], list[tuple[int, ...]], list[tuple[int, int]]]]] = {
    1: [(["default"], [], [])],
    3: [(["default", "ladder", "rope"], [(1, 2)], [])],
    4: [(["backDefault", "default", "ladder", "rope"], [(0, 2, 3)], [(0, 1)])],
    5: [(["default", "ladder", "ladder2", "rope", "rope2"], [(1, 2, 3, 4)], []),
        (["default", "ladder", "prone", "proneStab", "rope"], [(1, 4), (2, 3)], [(1, 2)])],
    6: [(["backDefault", "default", "ladder", "prone", "proneStab", "rope"], [(0, 2, 5), (3, 4)], [(0, 1)])],
    7: [(["default", "ladder", "ladder2", "rope", "rope2", "walk1", "walk2"], [(1, 2, 3, 4), (5, 6)], [(4, 5)]),
        (["default", "ladder", "ladder2", "prone", "proneStab", "rope", "rope2"], [(1, 2), (3, 4), (5, 6)], [(2, 3)])],
    9: [(["default", "ladder", "ladder2", "prone", "proneStab", "rope", "rope2", "walk1", "walk2"], [(1, 2), (3, 4), (7, 8)], [(2, 3)])],
    35: [(_ALL, [], [])],
    37: [(sorted({*_ALL, "ladder2", "rope2"}), [], [])],
}


def effect_names(signatures: list[Any]) -> tuple[list[str | None], bool]:
    """io 特效每段是哪個動作：``(名稱, 是不是整串都對上)``。*signatures* 是每段的指紋（同一串圖就相等）。

    整串對上的照樣板給名字；對不上的只認正面那段：字母順序裡排在 default 前面的只有 alert、backDefault，
    段數 20 以上的通常是從 alert 開始的整串，default 在第 2 段，其他的在第 1 段。"""
    n = len(signatures)
    for names, same, differ in _TEMPLATES.get(n, []):
        if all(len({signatures[i] for i in group}) == 1 for group in same) and all(signatures[a] != signatures[b] for a, b in differ):
            return list(names), True
    out: list[str | None] = [None] * n
    if n:
        out[1 if n >= 20 else 0] = "default"
    return out, False


def effect_signature(entry: dict) -> tuple:
    """一段的指紋：每格圖的雜湊與錨點。"""
    return tuple((hashlib.sha1((f.get("image") or "").encode("ascii")).hexdigest(), (f.get("origin") or {}).get("x"), (f.get("origin") or {}).get("y"))
                 for f in entry.get("frames") or [] if isinstance(f, dict))


def effect_entries(item: dict) -> list[dict]:
    effects = ((item.get("itemEffects") or {}).get("entries") or {}).get("effect")
    return [e for e in effects if isinstance(e, dict)] if isinstance(effects, list) else []


def collect_effect(item: dict, parts: Parts, z: str) -> tuple[dict[str, list[list[int]]], bool]:
    """io 的特效 → 紙娃娃的 ``e``（動作 → 每格 ``[部位, 毫秒]``）與是不是整串都認得。只收紙娃娃用得到的動作名稱。"""
    entries = effect_entries(item)
    names, whole = effect_names([effect_signature(e) for e in entries])
    out = {}
    for name, entry in zip(names, entries):
        if name not in avatar.EFFECT_ACTIONS:
            continue
        rows = []
        for frame in entry.get("frames") or []:
            if not isinstance(frame, dict):
                continue
            index = parts.add({**frame, "position": z, "mapOffset": {}})
            if index is not None:
                delay = frame.get("delay")
                rows.append([index, delay if isinstance(delay, int) and delay > 0 else avatar.EFFECT_DELAY])
        if rows:
            out[name] = rows
    return out, whole


_BACK = {"backDefault", "ladder", "rope"}


def effect_meta(category: str, actions: list[str], size: tuple[int, int], origin: tuple[int, int]) -> dict[str, list[int]]:
    """io 沒有的 pos、z（見 :func:`mapleexp.avatar.effect_meta`），照客戶端 56 件有特效的時裝統計的規則猜：

    - 帽子、臉飾這類：都是對眉心、畫在前面（客戶端的帽子 9 成以上是 [1, 2]）。
    - 鞋子：對腳底、畫在後面（[0, -1]）。
    - 披風（翅膀、光環）：正面那段的原點落在圖的下緣附近（原點 y ≥ 圖高 0.75 倍）是從腳底往上長的，對腳底；
      不然對眉心。正面、趴下畫在後面，背對鏡頭的（梯子、繩子、背面）畫在前面；原點在圖左邊外面的（跟在旁邊的小東西）
      都畫在前面。拿客戶端 56 件逐個動作比，對眉心或腳底約 9 成猜對。
    *category* 是紙娃娃的類別鍵（``cap``、``cape``…），*size*、*origin* 是正面那段第一格的圖。"""
    if category == "shoes":
        return {a: [0, -1] for a in actions}
    if category != "cape":
        return {a: [1, 2] for a in actions}
    pos = 0 if size[1] > 0 and origin[1] >= 0.75 * size[1] else 1
    if origin[0] < 0:                               # 原點在圖的左邊外面：跟在旁邊飄的小東西，客戶端都畫在前面
        return {a: [pos, 1] for a in actions}
    return {a: [pos, 2 if a in _BACK else -2] for a in actions}
