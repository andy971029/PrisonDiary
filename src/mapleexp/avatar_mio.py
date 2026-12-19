"""把 maplestory.io 的時裝資料轉成紙娃娃的格式（:mod:`mapleexp.avatar`），補客戶端沒有的時裝、髮型、臉型。

io 的 ``/api/<地區>/<版本>/item/<ID>`` 回傳 ``frameBooks``：動作 → ``frames`` → 每格的 ``effects``（部位名 →
``image`` 是 base64 的 PNG、``origin``、``mapOffset`` 是骨架點、``position`` 是圖層名稱），跟客戶端的
``<動作>/<格>/<部位>`` 是同一套東西，連結已經幫忙展開了。時裝武器另外有 ``frameBooksPerWeaponType``（武器類型 → 動作）。
io 沒有 ``Effect/ItemEff`` 的特效圖，圖只放在特效裡的時裝（每格都是 1×1 的空圖）轉不出來，跳過。

這裡只整理結構；圖的解碼、拼圖集在 ``scripts/import_avatar_mio.py``。
"""

from __future__ import annotations

import base64
import re
import hashlib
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


def _action(book: Any, parts: Parts) -> list[list[int]]:
    frames = book.get("frames") if isinstance(book, dict) else None
    rows = []
    for frame in frames or []:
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


def collect_default(books: dict, parts: Parts) -> dict[str, list[list[int]]]:
    """臉、臉飾這種只有一張的：跟客戶端一樣輸出成一格的 ``default``。"""
    rows = _action(books.get("default"), parts)
    return {"default": rows[:1]} if rows else {}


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
        data = {"a": collect_default(books, parts)}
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


_FACE_COLOR_SUFFIX = re.compile(r"\s*[（(][^()（）]{0,4}色[^()（）]{0,2}[)）]\s*$")


def face_style_name(name: str) -> str:
    """io 的臉型名稱帶顏色（``黑色很搶眼臉型``、``朦朧眼神整形(黑色瞳)``）：拿掉，同一款各色才是同一個名字。"""
    return avatar.style_name(_FACE_COLOR_SUFFIX.sub("", name.strip())) or name.strip()
