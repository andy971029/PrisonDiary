"""從本機安裝的正服《新楓之谷》（TWMS 64 位元分包 WZ，如 V284+）匯入紙娃娃缺少的時裝、髮型、臉型。

只轉「經典版客戶端沒有」的項目，跟既有的客戶端包互不重複。分兩段：

1. **轉檔**（``build``）：讀正服 ``Data/String/String_000.wz``（``Eqp.img``）、``Data/Effect/Effect_000.wz``
   （``ItemEff.img``）與 ``Data/Character/<部位>/``，轉成與客戶端相同的「JSON + WebP 圖集」，
   寫成 ``web/avatar/wz-*.bin``，目錄、圖示、縮圖存在 ``web/avatar-wz/``（``catalog.json``、
   ``icons.png``、``thumbs.png``）。時裝武器只收經典版有的 17 種武器類型（:data:`mapleexp.avatar.WEAPON_TYPES`）。
2. **合併**（:func:`merge`）：把 ``web/avatar-wz/`` 併進 ``web/avatar.json``、``web/avatar-effects.json``
   與圖示／縮圖圖集，再將整張 PNG 圖集切成 WebP 分段供網頁按捲動載入。優先順序為
   「經典版客戶端 > 正服 WZ」（客戶端的包排在後面，網頁照順序讀、後面的蓋前面的）。

用法：``python scripts/import_avatar_wz.py [--data "C:\\Program Files\\gamania Games\\MapleStory\\Data"]``
      ``python scripts/import_avatar_wz.py --merge-only``
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import io
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from mapleexp import avatar, wz  # noqa: E402

WEB = ROOT / "web"
OUT = WEB / "avatar.json"
DIR = WEB / "avatar"
EFFECTS = WEB / "avatar-effects.json"
WZ_DIR = WEB / "avatar-wz"
STATE = WZ_DIR / "merged.json"
PREFIX = "wz-"

CELL, COLS = 36, 56             # 跟 export_itembook.Atlas 一樣
SHEET = 448                     # 切段的格數：8 列（288 像素高），一段 WebP 一兩百 KB
LOSSY_THRESHOLD = 65536         # 單件無損 WebP 超過 64 KB（多為大片半透明光影特效）時，改比品質 92 + 無損透明通道，省空間且肉眼無感

# 依類別對應的 Data/Character 子資料夾
EQUIP_FOLDERS = ("Accessory", "Cap", "Cape", "Coat", "Glove", "Longcoat", "Pants", "Shield", "Shoes", "Weapon")
ALL_FOLDERS = ("Face", "Hair", *EQUIP_FOLDERS)

# 子行程全域狀態（每個 worker 只初始化一次，避免重複建索引與反覆序列化）
_STORE: wz.WzCanvasStore | None = None
_ITEM_EFF: tuple[dict[str, Any], bytes] | None = None
_WEAPON_KNOWN = {str(t) for t in avatar.WEAPON_TYPES}


# ---------- 圖集：一格 36×36，56 格一列 ----------

def to_cell(png: bytes | None):
    """一張圖縮進一格、置中（跟 Atlas.save 一樣）；沒有圖就是空格。"""
    from PIL import Image

    cell = Image.new("RGBA", (CELL, CELL))
    if png:
        image = Image.open(io.BytesIO(png)).convert("RGBA")
        if max(image.size) > CELL:
            image.thumbnail((CELL, CELL))
        cell.paste(image, ((CELL - image.width) // 2, (CELL - image.height) // 2))
    return cell


def read_cells(path: Path, count: int) -> list:
    from PIL import Image

    if not path.exists():
        return [Image.new("RGBA", (CELL, CELL)) for _ in range(count)]
    sheet = Image.open(path).convert("RGBA")
    cells = []
    for index in range(count):
        x, y = index % COLS * CELL, index // COLS * CELL
        cells.append(sheet.crop((x, y, x + CELL, y + CELL)) if y + CELL <= sheet.height else Image.new("RGBA", (CELL, CELL)))
    return cells


def write_cells(path: Path, cells: list) -> None:
    from PIL import Image

    rows = max(1, -(-len(cells) // COLS))
    sheet = Image.new("RGBA", (COLS * CELL, rows * CELL))
    for index, cell in enumerate(cells):
        sheet.paste(cell, (index % COLS * CELL, index // COLS * CELL))
    sheet.save(path, optimize=True)


def cell_count(path: Path) -> int:
    from PIL import Image

    if not path.exists():
        return 0
    with Image.open(path) as sheet:
        return sheet.width // CELL * (sheet.height // CELL)


def _split_one(png_str: str) -> None:
    from PIL import Image

    png = Path(png_str)
    height = SHEET // COLS * CELL
    for stale in DIR.glob(f"{png.stem}.*.webp"):
        stale.unlink()
    sheet = Image.open(png).convert("RGBA")
    for part in range(-(-sheet.height // height)):
        sheet.crop((0, part * height, sheet.width, min(sheet.height, (part + 1) * height))).save(
            DIR / f"{png.stem}.{part}.webp", "WEBP", lossless=True, quality=100, method=6
        )


def split_sheets(index: dict) -> None:
    """圖示與髮型、臉型縮圖的整張 PNG 切成一段段 WebP（``icons.3.webp``：第 3 段，``SHEET`` 格一段），
    ``avatar.json`` 記 ``sheet``。網頁清單只載捲到的那幾段，不用先等整張幾 MB 的圖；整張 PNG 留在 repo
    給下次合併用，不發布（``publish_avatar.py`` 跳過 PNG）。"""
    pngs = [str(p) for p in sorted(DIR.glob("*.png"))]
    with ProcessPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 1)) as pool:
        list(pool.map(_split_one, pngs))
    index["sheet"] = SHEET


# ---------- 轉檔 ----------

def _init_worker(data_dir_str: str, vhash: int, ver_enc: int) -> None:
    global _STORE, _ITEM_EFF
    data_dir = Path(data_dir_str)
    _STORE = wz.WzCanvasStore(data_dir, vhash, ver_enc, max_imgs=48)
    atexit.register(_STORE.close)
    _ITEM_EFF = _STORE.load_img(data_dir / "Effect", "ItemEff.img")


def pack_key(item_id: int) -> str:
    """正服補進來的包名（``wz-`` 開頭），切細讓每包都遠小於 GitHub 50 MB 警告線。"""
    if item_id < 30000 or avatar.is_face(item_id):
        return f"{PREFIX}face{item_id // 5000}"
    if avatar.is_hair(item_id):
        return f"{PREFIX}hair{item_id // 2000}"
    if item_id >= 1700000:
        return f"{PREFIX}weapon{item_id // 50}"
    cat = f"{item_id:08d}"[1:4]
    if cat in ("105", "110"):
        return f"{PREFIX}equip{cat}_{item_id // 500}"
    if cat in ("100", "107"):
        return f"{PREFIX}equip{cat}_{item_id // 1000}"
    return f"{PREFIX}equip{item_id // 10000}"


def write_packs(packs: dict[str, list[tuple[int, bytes, bytes]]]) -> list:
    index = []
    for key in sorted(packs):
        entries = sorted(packs[key], key=lambda e: e[0])
        blob = b"".join(j + w for _, j, w in entries)
        name = f"{key}.{hashlib.sha1(blob).hexdigest()[:10]}.bin"
        (DIR / name).write_bytes(blob)
        index.append([name, [[i, len(j), len(w)] for i, j, w in entries]])
    return index


def _hair_thumb(tree: dict[str, Any], raw: bytes, store: wz.WzCanvasStore) -> bytes | None:
    from PIL import Image

    default = tree.get("default")
    if not isinstance(default, dict):
        return None
    layers = []
    for part in ("hair", "hairOverHead"):
        path, node = avatar.resolve(tree, ["default", part])
        if node is None:
            continue
        im = store.resolve_canvas(tree, raw, "/".join(path))
        if im is not None:
            layers.append((im, round(node["origin"].x), round(node["origin"].y)))
    if not layers:
        for part, val in default.items():
            if not isinstance(val, (dict, str)):
                continue
            path, node = avatar.resolve(tree, ["default", part])
            if node is None:
                continue
            im = store.resolve_canvas(tree, raw, "/".join(path))
            if im is not None:
                layers.append((im, round(node["origin"].x), round(node["origin"].y)))
    if not layers:
        return None
    left = max(o[1] for o in layers)
    top = max(o[2] for o in layers)
    width = max(o[0].width - o[1] for o in layers) + left
    height = max(o[0].height - o[2] for o in layers) + top
    out = Image.new("RGBA", (width, height))
    for im, ox, oy in layers:
        out.alpha_composite(im, (left - ox, top - oy))
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def _face_thumb(tree: dict[str, Any], raw: bytes, store: wz.WzCanvasStore) -> bytes | None:
    for probe in (["default", "face"], ["blink", "0", "face"]):
        path, node = avatar.resolve(tree, probe)
        if node is None:
            continue
        im = store.resolve_canvas(tree, raw, "/".join(path))
        if im is not None:
            buf = io.BytesIO()
            im.save(buf, "PNG")
            return buf.getvalue()
    return None


def _equip_icon(tree: dict[str, Any], raw: bytes, store: wz.WzCanvasStore) -> bytes | None:
    for key in ("iconRaw", "icon"):
        im = store.resolve_canvas(tree, raw, f"info/{key}")
        if im is not None:
            buf = io.BytesIO()
            im.save(buf, "PNG")
            return buf.getvalue()
    return None


def _collect_face(tree: dict[str, Any], parts: avatar.Parts) -> dict[str, list[list[int]]]:
    data = avatar.collect_default(tree, parts)
    if data:
        return data
    # 少數臉型 default 空著，改取 blink 第 0 格（睜眼）
    blink = tree.get("blink")
    if isinstance(blink, dict) and isinstance(blink.get("0"), dict):
        used = []
        for part, val in blink["0"].items():
            if isinstance(val, (dict, str)):
                path, node = avatar.resolve(tree, ["blink", "0", part])
                if node is not None:
                    used.append(parts.add(path, node))
        if used:
            return {"default": [used]}
    return {}


def _encode_atlas(sheet) -> bytes:
    """圖集編碼成 WebP：一般像素小圖一律無損；超過 64 KB 的大特效圖比對品質 92（透明通道維持 100% 無損）取較小者。"""
    buf = io.BytesIO()
    sheet.save(buf, "WEBP", lossless=True, quality=100, method=4)
    raw = buf.getvalue()
    if len(raw) > LOSSY_THRESHOLD:
        alt = io.BytesIO()
        sheet.save(alt, "WEBP", lossless=False, quality=92, alpha_quality=100, method=4)
        alt_bytes = alt.getvalue()
        if len(alt_bytes) < len(raw):
            return alt_bytes
    return raw


def _build_one(task: tuple[int, str, str, int, int, bool]) -> tuple:
    """子行程轉單件：回傳 ``(id, json_bytes, webp_bytes, thumb_png, weapon_groups, except_link, vslot, fx)`` 或 ``(id, None, 原因)``。"""
    from export_avatar import pack

    item_id, folder, wz_path_str, off, sz, check_cash = task
    store = _STORE
    assert store is not None
    with open(wz_path_str, "rb") as f:
        f.seek(off)
        raw = f.read(sz)
    try:
        tree = wz.parse_img(raw)
    except Exception as err:
        return item_id, None, f"解析失敗：{type(err).__name__}"

    info = tree.get("info") if isinstance(tree.get("info"), dict) else {}
    if check_cash and not info.get("cash"):
        return item_id, None, "非現金道具"

    parts = avatar.Parts()
    weapon_groups: list[str] = []
    if folder == "Weapon":
        # 只保留經典版有的 17 種武器類型
        groups = [g for g in avatar.weapon_groups(tree) if g in _WEAPON_KNOWN]
        weapons = {g: a for g in groups if (a := avatar.collect_actions(tree, [g], parts))}
        weapon_groups = sorted(weapons)
        data: dict[str, Any] = {"w": weapons} if weapons else {}
    elif folder == "Face":
        data = {"a": _collect_face(tree, parts)}
    else:
        data = {"a": avatar.collect_actions(tree, [], parts) or avatar.collect_default(tree, parts)}

    fx: dict[str, list[int]] | None = None
    if _ITEM_EFF is not None and folder not in ("Hair", "Face"):
        eff_tree, _ = _ITEM_EFF
        effect = avatar.collect_effect(eff_tree, str(item_id), parts, "ItemEff")
        if effect:
            data["e"] = effect
            meta = avatar.effect_meta(eff_tree, str(item_id))
            if meta:
                fx = meta

    if not parts.rows or not any(data.values()):
        return item_id, None, "沒有動作或圖"

    crops = []
    for row in parts.rows:
        if row.get("sheet") == "ItemEff" and _ITEM_EFF is not None:
            crops.append(store.resolve_canvas(_ITEM_EFF[0], _ITEM_EFF[1], row["path"]))
        else:
            crops.append(store.resolve_canvas(tree, raw, row["path"]))

    usable = [c for c in crops if c is not None]
    if not usable:
        return item_id, None, "圖解不出來"
    # 全是 1×1 空圖且沒有 ItemEff 特效（例如透明裝備）：跳過
    if avatar.is_blank([c.size for c in usable]) and "e" not in data:
        return item_id, None, "全是空圖"

    # 同一張像素圖在多組動作／_outlink 裡共用時，圖集只排一次、table 指向同一格（純無損去重）
    uniq_crops = []
    crop_keys: list[int | None] = []
    seen_img: dict[tuple[int, int, bytes], int] = {}
    for crop in crops:
        if crop is None:
            crop_keys.append(None)
            continue
        digest = (crop.width, crop.height, hashlib.sha1(crop.tobytes()).digest())
        idx = seen_img.get(digest)
        if idx is None:
            idx = len(uniq_crops)
            seen_img[digest] = idx
            uniq_crops.append(crop)
        crop_keys.append(idx)

    spots, sheet = pack(uniq_crops)
    table = []
    for row, idx in zip(parts.rows, crop_keys):
        if idx is None:
            table.append(None)
            continue
        crop = uniq_crops[idx]
        table.append([*spots[idx], crop.width, crop.height, *row["origin"], row["z"], row["map"]])

    webp_bytes = _encode_atlas(sheet)
    data["p"] = table
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if folder == "Face":
        picture = _face_thumb(tree, raw, store)
    elif folder == "Hair":
        picture = _hair_thumb(tree, raw, store)
    else:
        picture = _equip_icon(tree, raw, store)

    vslot = info.get("vslot") if isinstance(info.get("vslot"), str) else None
    except_link = bool(info.get("exceptLinkCashWeaponData"))
    return item_id, body, webp_bytes, picture, weapon_groups, except_link, vslot, fx


def _load_eqp_names(data_dir: Path, vhash: int, ver_enc: int) -> dict[int, str]:
    with wz.WzCanvasStore(data_dir, vhash, ver_enc, max_imgs=4) as store:
        loaded = store.load_img(data_dir / "String", "Eqp.img")
    if loaded is None:
        raise FileNotFoundError(f"在 {data_dir / 'String'} 找不到 Eqp.img")
    eqp = loaded[0].get("Eqp") or {}
    out: dict[int, str] = {}
    for cat_dict in eqp.values():
        if not isinstance(cat_dict, dict):
            continue
        for sid, rec in cat_dict.items():
            if sid.isdigit() and isinstance(rec, dict):
                name = (rec.get("name") or "").strip()
                if name:
                    out[int(sid)] = name
    return out


def _base_avatar_index() -> dict[str, Any]:
    """讀合併 ``wz-`` 之前的 ``avatar.json``（若已合併過 ``wz-`` 先在記憶體退回，不改磁碟）。"""
    text = OUT.read_text(encoding="utf-8")
    index = json.loads(text)
    if STATE.exists() and (WZ_DIR / "catalog.json").exists():
        state = json.loads(STATE.read_text(encoding="utf-8"))
        if state.get("hash") == hashlib.sha1(text.encode("utf-8")).hexdigest():
            catalog = json.loads((WZ_DIR / "catalog.json").read_text(encoding="utf-8"))
            index = unmerge(index, state, catalog)
    return index


def build(data_dir: Path, workers: int, only_ids: set[int] | None = None) -> int:
    ver, vhash = wz.detect_version(data_dir)
    _, ver_enc = wz.version_hash(ver)
    print(f"正服 WZ：{data_dir}（版本 V{ver}，hash=0x{vhash:08x}）", file=sys.stderr, flush=True)

    names = _load_eqp_names(data_dir, vhash, ver_enc)
    base = _base_avatar_index()
    client_have = (
        {e["id"] for v in base["items"].values() for e in v}
        | {int(i) for kind in ("hair", "face") for s in base[kind] for i in s["c"].values()}
    )

    # 借用現有 avatar.json 裡客戶端記下的時裝武器連結表（LinkCashWeaponData）
    link: dict[str, int] = {}
    for entry in base["items"].get("weapon", []):
        link.update(entry.get("l") or {})

    tasks: list[tuple[int, str, str, int, int, bool]] = []
    seen_ids: set[int] = set()
    for folder in ALL_FOLDERS:
        fdir = data_dir / "Character" / folder
        if not fdir.is_dir():
            continue
        for wz_path in sorted(fdir.glob(f"{folder}_*.wz")):
            for img_name, (off, sz) in wz.list_wz(wz_path, vhash, ver_enc).items():
                stem = img_name.removesuffix(".img")
                if not stem.isdigit():
                    continue
                iid = int(stem)
                if iid in seen_ids or iid in client_have or iid not in names:
                    continue
                if only_ids is not None and iid not in only_ids:
                    continue
                if folder == "Face":
                    if not avatar.is_face(iid):
                        continue
                    check_cash = False
                elif folder == "Hair":
                    if not avatar.is_hair(iid):
                        continue
                    check_cash = False
                else:
                    if f"{iid:08d}"[1:4] not in avatar.CATEGORIES:
                        continue
                    check_cash = True
                seen_ids.add(iid)
                tasks.append((iid, folder, str(wz_path), off, sz, check_cash))

    tasks.sort(key=lambda t: t[0])
    print(f"掃描候選：{len(tasks)} 件（已排除經典版客戶端既有 {len(client_have)} 件）", file=sys.stderr, flush=True)

    packs: dict[str, list[tuple[int, bytes, bytes]]] = {}
    catalog: dict[str, Any] = {"source": f"TWMS retail V{ver}", "items": {}, "hair": {}, "face": {}, "fx": {}}
    icons, thumbs = [], []
    skipped: dict[str, int] = {}
    total = 0

    with ProcessPoolExecutor(
        max_workers=workers,
        initializer=_init_worker,
        initargs=(str(data_dir), vhash, ver_enc),
    ) as pool:
        for done, result in enumerate(pool.map(_build_one, tasks, chunksize=16), 1):
            item_id, body = result[0], result[1]
            if body is None:
                skipped[result[2]] = skipped.get(result[2], 0) + 1
                continue
            _, _, webp, picture, groups, except_link, vslot, fx = result
            if fx:
                catalog["fx"][str(item_id)] = fx
            name = names[item_id]
            packs.setdefault(pack_key(item_id), []).append((item_id, body, webp))
            total += len(body) + len(webp)
            if avatar.is_face(item_id) or avatar.is_hair(item_id):
                kind = "face" if avatar.is_face(item_id) else "hair"
                label = avatar.style_name(name) if kind == "hair" else avatar.face_style_name(name)
                entry: dict[str, Any] = {"n": label}
                if picture:
                    entry["t"] = len(thumbs)
                    thumbs.append(to_cell(picture))
                catalog[kind][str(item_id)] = entry
            else:
                key = avatar.CATEGORIES[f"{item_id:08d}"[1:4]][0]
                entry = {"id": item_id, "n": name}
                if vslot:
                    entry["v"] = vslot
                if groups:
                    fake_tree: dict[str, Any] = {g: {"stand1": {}} for g in groups}
                    if except_link:
                        fake_tree["info"] = {"exceptLinkCashWeaponData": 1}
                    types, art = avatar.weapon_types(fake_tree, link)
                    entry["g"] = types
                    if art:
                        entry["l"] = art
                if picture:
                    entry["ic"] = len(icons)
                    icons.append(to_cell(picture))
                catalog["items"].setdefault(key, []).append(entry)
            if done % 2000 == 0:
                print(f"  {done}/{len(tasks)}，{total / 1048576:.1f} MB", file=sys.stderr, flush=True)

    WZ_DIR.mkdir(exist_ok=True)
    for stale in DIR.glob(PREFIX + "*"):
        stale.unlink()
    index = write_packs(packs)
    catalog["packs"] = index
    write_cells(WZ_DIR / "icons.png", icons or [to_cell(None)])
    write_cells(WZ_DIR / "thumbs.png", thumbs or [to_cell(None)])
    (WZ_DIR / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    count = sum(len(v) for v in catalog["items"].values())
    print(
        f"正服轉好：{count} 件時裝、{len(catalog['hair'])} 個髮型顏色、{len(catalog['face'])} 個臉型顏色，"
        f"{len(catalog['fx'])} 件特效定位，{len(index)} 包 {total / 1048576:.1f} MB；跳過 {skipped}",
        file=sys.stderr,
        flush=True,
    )
    return 0


# ---------- 合併與退回 ----------

def merge_effects() -> None:
    """正服的 ``ItemEff`` 定位併進 ``web/avatar-effects.json``（優先順序：經典版客戶端 > 正服 WZ）。

    ``scripts/export_avatar_effects.py`` 從客戶端重寫後也會呼叫這支。"""
    if not (WZ_DIR / "catalog.json").exists() or not EFFECTS.exists():
        return
    fx = json.loads((WZ_DIR / "catalog.json").read_text(encoding="utf-8")).get("fx") or {}
    data = json.loads(EFFECTS.read_text(encoding="utf-8"))
    index = json.loads(OUT.read_text(encoding="utf-8"))
    client = {i for name, entries in index["packs"] if not name.startswith(PREFIX) for i, _, _ in entries}
    merged = {k: v for k, v in data.items() if int(k) in client}
    for k, v in fx.items():
        if int(k) not in client:
            merged[k] = v
    EFFECTS.write_text(
        json.dumps(dict(sorted(merged.items(), key=lambda kv: int(kv[0]))), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )


def unmerge(index: dict, state: dict, catalog: dict) -> dict:
    """把上次併進的 ``wz-`` 資料退回原狀（還原新增的時裝／顏色／新款、圖層表與包）。"""
    ids = {e["id"] for v in catalog["items"].values() for e in v}
    for key in index["items"]:
        index["items"][key] = [e for e in index["items"][key] if e["id"] not in ids]
    for kind in ("hair", "face"):
        extra = {int(i) for i in catalog[kind]}
        styles = index[kind][: state["styles"][kind]]
        for style in styles:
            style["c"] = {c: i for c, i in style["c"].items() if int(i) not in extra}
        index[kind] = styles
    index["packs"] = [p for p in index["packs"] if not p[0].startswith(PREFIX)]
    if "origOrder" in state:
        index["order"] = state["origOrder"]
    return index


def merge(*, do_split: bool = True) -> int:
    """把 ``web/avatar-wz/`` 併進 ``web/avatar.json``；可重複執行（先退回上次合併再重併）。"""
    if not (WZ_DIR / "catalog.json").exists():
        index = json.loads(OUT.read_text(encoding="utf-8"))
        if do_split:
            split_sheets(index)
            OUT.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return 0
    catalog = json.loads((WZ_DIR / "catalog.json").read_text(encoding="utf-8"))
    text = OUT.read_text(encoding="utf-8")
    index = json.loads(text)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else None
    if state and state.get("hash") == hashlib.sha1(text.encode("utf-8")).hexdigest():
        index = unmerge(index, state, catalog)
        icon_base, style_base = state["icons"], state["styles"]
    else:
        icon_base = cell_count(DIR / "icons.png")
        style_base = {kind: len(index[kind]) for kind in ("hair", "face")}

    orig_order = list(index.get("order", []))

    # 時裝：客戶端沒有的才加；圖示接在客戶端圖示的後面
    have = {e["id"] for v in index["items"].values() for e in v}
    wz_icons = read_cells(WZ_DIR / "icons.png", cell_count(WZ_DIR / "icons.png"))
    cells = read_cells(DIR / "icons.png", icon_base)
    added_items = 0
    for key, entries in catalog["items"].items():
        target = index["items"].setdefault(key, [])
        for entry in entries:
            if entry["id"] in have:
                continue
            new_entry = dict(entry)
            if new_entry.get("ic") is not None:
                cells.append(wz_icons[new_entry["ic"]])
                new_entry["ic"] = len(cells) - 1
            target.append(new_entry)
            added_items += 1
        target.sort(key=lambda e: e["id"])
    write_cells(DIR / "icons.png", cells)

    # 髮型、臉型：同一款補顏色、新款接後面
    wz_thumbs = read_cells(WZ_DIR / "thumbs.png", cell_count(WZ_DIR / "thumbs.png"))
    added_styles: dict[str, tuple[int, int]] = {}
    for kind, key_fn, color_fn in (
        ("hair", lambda i: i // 10, lambda i: i % 10),
        ("face", lambda i: (i // 1000, i % 100), lambda i: i // 100 % 10),
    ):
        styles = index[kind]
        extra = {int(sid): entry["n"] for sid, entry in catalog[kind].items()}
        added, fresh = avatar.merge_styles(styles, extra, key_fn, color_fn)
        next_ic = max([s["ic"] for s in styles if s.get("ic") is not None] + [-1]) + 1
        for pos in sorted({p for p, _ in fresh}):
            if styles[pos].get("ic") is None:
                styles[pos]["ic"] = next_ic
                next_ic += 1
        colors = sorted({c for s in styles for c in s["c"]}, key=int)
        sheets = {c: read_cells(DIR / f"{kind}{c}.png", next_ic) for c in colors}
        for pos, iid in added + fresh:
            entry = catalog[kind][str(iid)]
            if entry.get("t") is not None:
                sheets[str(color_fn(iid))][styles[pos]["ic"]] = wz_thumbs[entry["t"]]
        for c, cells_of in sheets.items():
            write_cells(DIR / f"{kind}{c}.png", cells_of)
        added_styles[kind] = (len(added) + len(fresh), len(styles) - style_base[kind])

    # 包順序：wz-* → 經典版客戶端（後面的蓋前面的：經典版客戶端 > 正服 WZ）
    client_packs = [p for p in index["packs"] if not p[0].startswith(PREFIX)]
    index["packs"] = [*catalog["packs"], *client_packs]
    index.pop("blank", None)
    index["order"] = avatar.ORDER

    OUT.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    merge_effects()
    if do_split:
        split_sheets(index)
        text = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
        OUT.write_text(text, encoding="utf-8")
    else:
        text = OUT.read_text(encoding="utf-8")

    STATE.write_text(
        json.dumps(
            {
                "hash": hashlib.sha1(text.encode("utf-8")).hexdigest(),
                "icons": icon_base,
                "styles": style_base,
                "origOrder": orig_order,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(
        f"正服併進 {OUT.name}：時裝 +{added_items} 件；"
        f"髮型 +{added_styles['hair'][0]} 色（新款 {added_styles['hair'][1]}）；"
        f"臉型 +{added_styles['face'][0]} 色（新款 {added_styles['face'][1]}）",
        file=sys.stderr,
        flush=True,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=None, help="正服 Data 目錄（預設自動偵測）")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--merge-only", action="store_true", help="只合併 web/avatar-wz/，不重新轉檔")
    parser.add_argument("--ids", type=Path, default=None, help="選用：只轉指定 JSON 陣列裡的 ID")
    args = parser.parse_args()
    if not args.merge_only:
        data_dir = args.data or wz.find_retail_data_dir()
        if data_dir is None or not (data_dir / "Character").is_dir():
            print("找不到正服新楓之谷 Data 目錄，請用 --data 指定或設定 MAPLEEXP_RETAIL_DIR", file=sys.stderr)
            return 1
        only_ids = {int(i) for i in json.loads(args.ids.read_text(encoding="utf-8"))} if args.ids else None
        if build(data_dir, args.workers, only_ids):
            return 1
    return merge()


if __name__ == "__main__":
    sys.exit(main())
