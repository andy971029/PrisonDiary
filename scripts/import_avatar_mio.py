"""把 maplestory.io 抓下來的時裝（``scripts/fetch_avatar_mio.py``）轉成紙娃娃的格式，併進 ``web/avatar.json``。

客戶端沒有、io 有的時裝、髮型、臉型都補上。分兩段：

1. **轉檔**（``build``）：讀 ``.cache/mio/<地區>-<版本>/`` 的原始資料，每件轉成跟客戶端匯出一樣的「JSON + WebP 圖集」，
   併成 ``web/avatar/mio-*.bin``（包名前面加 ``mio-``，跟客戶端的包分開）；目錄、圖示、髮型臉型縮圖放在
   ``web/avatar-mio/``（``catalog.json``、``icons.png``、``thumbs.png``）。這段要抓下來的原始資料，只在補資料時跑。
2. **合併**（:func:`merge`）：把 ``web/avatar-mio/`` 併進 ``web/avatar.json`` 與圖示、縮圖圖集。不用原始資料，
   ``scripts/export_avatar.py`` 從客戶端重新匯出後也會叫這段，補進來的不會被蓋掉；客戶端有的那件以客戶端為準。

用法：``python scripts/import_avatar_mio.py [--region TWMS --version 256]``（轉檔加合併）、``--merge-only``（只合併）、
``--placeholders``（只重做沒有圖、用替代底圖的那幾件再合併）。
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import io
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from mapleexp import avatar, avatar_mio  # noqa: E402

WEB = ROOT / "web"
OUT = WEB / "avatar.json"
DIR = WEB / "avatar"
MIO = WEB / "avatar-mio"
CELL, COLS = 36, 56            # 跟 export_itembook.Atlas 一樣
PREFIX = "mio-"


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


# ---------- 轉檔 ----------

def pack_key(item_id: int) -> str:
    """io 補的放哪一包：跟客戶端一樣分，只是時裝武器 io 的動作、類型都畫齊了，一件兩三百 KB，
    200 件一包會超過 GitHub 50 MB 的警告線，改成 50 件一包。披風補上特效圖之後也會超過，照編號每 500 件分一包。"""
    if item_id >= 1700000:
        return f"{PREFIX}weapon{item_id // 50}"
    if f"{item_id:08d}"[1:4] == "110":
        return f"{PREFIX}cape{item_id // 500}"
    return PREFIX + avatar.pack_key(item_id)


def write_packs(packs: dict[str, list[tuple[int, bytes, bytes]]]) -> list:
    """跟 export_avatar.write_packs 一樣，寫成 ``web/avatar/<包名>.<雜湊>.bin``。"""
    index = []
    for key in sorted(packs):
        entries = sorted(packs[key], key=lambda e: e[0])
        blob = b"".join(j + w for _, j, w in entries)
        name = f"{key}.{hashlib.sha1(blob).hexdigest()[:10]}.bin"
        (DIR / name).write_bytes(blob)
        index.append([name, [[i, len(j), len(w)] for i, j, w in entries]])
    return index


def hair_thumb(books: dict):
    """髮型縮圖：正面 default 的頭髮兩層照 origin 疊起來（跟 export_avatar.hair_thumb 一樣）。"""
    from PIL import Image

    frames = (books.get("default") or {}).get("frames") or [{}]
    effects = frames[0].get("effects") or {}
    layers = []
    for part in ("hair", "hairOverHead"):
        layer = effects.get(part)
        if isinstance(layer, dict) and layer.get("image"):
            image = Image.open(io.BytesIO(base64.b64decode(layer["image"]))).convert("RGBA")
            origin = layer.get("origin") or {}
            layers.append((image, int(origin.get("x", 0)), int(origin.get("y", 0))))
    if not layers:
        return None
    left = max(o[1] for o in layers)
    top = max(o[2] for o in layers)
    out = Image.new("RGBA", (max(o[0].width - o[1] for o in layers) + left, max(o[0].height - o[2] for o in layers) + top))
    for image, ox, oy in layers:
        out.alpha_composite(image, (left - ox, top - oy))
    buffer = io.BytesIO()
    out.save(buffer, "PNG")
    return buffer.getvalue()


def face_thumb(books: dict) -> bytes | None:
    for key in ("default", "blink"):
        frames = (books.get(key) or {}).get("frames") or [{}]
        layer = (frames[0].get("effects") or {}).get("face")
        if isinstance(layer, dict) and layer.get("image"):
            return base64.b64decode(layer["image"])
    return None


def build_one(path: str) -> tuple | None:
    """一件：``(ID, JSON, WebP, 圖示或縮圖 PNG, 武器類型, vslot, 特效定位)``；轉不出來回傳 ``(ID, None, 原因)``。在子行程跑。

    圖只做在特效裡的（一般部位都是 1×1 的空圖）改讀 io 的 ``itemEffects``（:func:`mapleexp.avatar_mio.collect_effect`），
    特效定位照 :func:`mapleexp.avatar_mio.effect_meta` 猜，跟客戶端一樣放進 ``avatar-effects.json``。"""
    from PIL import Image
    from export_avatar import pack

    item_id = int(Path(path).name.split(".")[0])
    item = json.loads(gzip.decompress(Path(path).read_bytes()))
    converted = avatar_mio.convert(item)
    entries = avatar_mio.effect_entries(item)
    if converted is None and not entries:
        return item_id, None, "沒有圖"
    data, parts = converted or ({"a": {}}, avatar_mio.Parts())
    sizes = [Image.open(io.BytesIO(row["png"])).size for row in parts.rows]
    fx = None
    if not sizes or avatar_mio.is_blank(sizes):
        if not entries:
            return item_id, None, "圖在特效裡（io 沒有）"
        category = avatar.CATEGORIES.get(f"{item_id:08d}"[1:4], ("",))[0]
        first = len(parts.rows)                     # 這之後加的部位是特效的
        effect, _ = avatar_mio.collect_effect(item, parts, avatar.EFFECT_OVER)
        if "default" not in effect:
            return item_id, None, "特效對不上"
        row = parts.rows[effect["default"][0][0]]
        size = Image.open(io.BytesIO(row["png"])).size
        fx = avatar_mio.effect_meta(category, list(effect), size, tuple(row["origin"]))
        behind = fx["default"][1] < 0
        for rows in effect.values():                # 部位的圖層照正面那段畫在前面還是後面（網頁有定位就照定位）
            for index, _ in rows:
                if index >= first:
                    parts.rows[index]["z"] = avatar.EFFECT_BELOW if behind else avatar.EFFECT_OVER
        data["e"] = effect
    crops = [Image.open(io.BytesIO(row["png"])).convert("RGBA") for row in parts.rows]
    spots, sheet = pack(crops)
    data["p"] = [[*spot, c.width, c.height, *row["origin"], row["z"], row["map"]] for spot, c, row in zip(spots, crops, parts.rows)]
    buffer = io.BytesIO()
    sheet.save(buffer, "WEBP", lossless=True, quality=100, method=4)
    books = item.get("frameBooks") or {}
    if avatar.is_face(item_id):
        picture = face_thumb(books)
    elif avatar.is_hair(item_id):
        picture = hair_thumb(books)
    else:
        picture = avatar_mio.icon_png(item)
    return (item_id, json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), buffer.getvalue(), picture,
            sorted(data.get("w", {})), avatar_mio.vslot(item), fx)


def build(region: str, version: str, workers: int) -> int:
    from fetch_avatar_mio import cache_dir, load_list

    cache = cache_dir(region, version)
    names = {x["id"]: (x.get("name") or "").strip() for x in load_list(cache, region, version)}
    files = sorted(str(p) for p in cache.glob("*.json.gz") if not p.name.startswith("_"))
    print(f"轉檔：{len(files)} 件", file=sys.stderr, flush=True)
    base = json.loads(OUT.read_text(encoding="utf-8"))
    link: dict[str, int] = {}
    for entry in base["items"].get("weapon", []):
        link.update(entry.get("l") or {})

    packs: dict[str, list[tuple[int, bytes, bytes]]] = {}
    catalog: dict = {"source": f"maplestory.io {region} {version}", "items": {}, "hair": {}, "face": {}, "fx": {}}
    icons, thumbs = [], []
    skipped: dict[str, int] = {}
    total = 0
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for done, result in enumerate(pool.map(build_one, files, chunksize=8), 1):
            item_id, body = result[0], result[1]
            if body is None:
                skipped[result[2]] = skipped.get(result[2], 0) + 1
                continue
            _, _, webp, picture, groups, slot, fx = result
            if fx:
                catalog["fx"][str(item_id)] = fx
            name = names.get(item_id) or ""
            if not name:
                skipped["沒有名字"] = skipped.get("沒有名字", 0) + 1
                continue
            packs.setdefault(pack_key(item_id), []).append((item_id, body, webp))
            total += len(body) + len(webp)
            if avatar.is_face(item_id) or avatar.is_hair(item_id):
                kind = "face" if avatar.is_face(item_id) else "hair"
                entry = {"n": avatar.style_name(name) if kind == "hair" else avatar_mio.face_style_name(name)}
                if picture:
                    entry["t"] = len(thumbs)
                    thumbs.append(to_cell(picture))
                catalog[kind][str(item_id)] = entry
            else:
                key = avatar.CATEGORIES[f"{item_id:08d}"[1:4]][0]
                entry = {"id": item_id, "n": name}
                if slot:
                    entry["v"] = slot
                if groups:
                    types, art = avatar_mio.weapon_entry(groups, link)
                    entry["g"] = types
                    if art:
                        entry["l"] = art
                if picture:
                    entry["ic"] = len(icons)
                    icons.append(to_cell(picture))
                catalog["items"].setdefault(key, []).append(entry)
            if done % 1000 == 0:
                print(f"  {done}/{len(files)}，{total / 1048576:.0f} MB", file=sys.stderr, flush=True)

    MIO.mkdir(exist_ok=True)
    for stale in DIR.glob(PREFIX + "*"):
        stale.unlink()
    index = write_packs(packs)
    catalog["packs"] = index
    write_cells(MIO / "icons.png", icons or [to_cell(None)])
    write_cells(MIO / "thumbs.png", thumbs or [to_cell(None)])
    (MIO / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    count = sum(len(v) for v in catalog["items"].values())
    print(f"轉好：{count} 件時裝、{len(catalog['hair'])} 個髮型顏色、{len(catalog['face'])} 個臉型顏色，"
          f"{len(index)} 包 {total / 1048576:.0f} MB；跳過 {skipped}", file=sys.stderr)
    return placeholders(region, version)


# ---------- 沒有圖的：列出來，用替代的底圖 ----------

BLANK_LABELS = {"none": "?", "404": "404"}      # io 的資料裡沒有圖／io 回 404


def blank_cell(kind: str):
    """替代的底圖：灰底圓角方塊，中間寫「?」（io 沒有圖）或「404」（io 抓不到），兩種一看就分得出來。"""
    from PIL import Image, ImageDraw, ImageFont

    cell = Image.new("RGBA", (CELL, CELL))
    draw = ImageDraw.Draw(cell)
    fill, ink = ((210, 214, 220, 255), (90, 96, 108, 255)) if kind == "none" else ((236, 214, 214, 255), (150, 60, 60, 255))
    draw.rounded_rectangle((3, 3, CELL - 4, CELL - 4), radius=6, fill=fill, outline=ink, width=2)
    text = BLANK_LABELS[kind]
    font = ImageFont.load_default(size=18 if len(text) == 1 else 11)
    box = draw.textbbox((0, 0), text, font=font)
    draw.text(((CELL - (box[2] - box[0])) / 2 - box[0], (CELL - (box[3] - box[1])) / 2 - box[1]), text, font=font, fill=ink)
    return cell


def placeholders(region: str, version: str) -> int:
    """io 抓不到（``.missing``）或資料裡沒有任何圖的，也列進目錄，圖示、縮圖用 :func:`blank_cell`，標 ``"x"``（``none``／``404``）、
    沒有包；合併時記進 ``avatar.json`` 的 ``blank``，網頁就不去抓、只說這件沒有圖。圖只在特效裡的（io 沒有 ItemEff）不列。
    可以重複跑：先拿掉上次加的再加。"""
    from fetch_avatar_mio import cache_dir, load_list

    cache = cache_dir(region, version)
    listing = {x["id"]: x for x in load_list(cache, region, version)}
    catalog = json.loads((MIO / "catalog.json").read_text(encoding="utf-8"))
    for key in catalog["items"]:
        catalog["items"][key] = [e for e in catalog["items"][key] if "x" not in e]
    for kind in ("hair", "face"):
        catalog[kind] = {i: e for i, e in catalog[kind].items() if "x" not in e}
    have = {e["id"] for v in catalog["items"].values() for e in v} | {int(i) for k in ("hair", "face") for i in catalog[k]}

    found: dict[int, tuple[str, str | None]] = {}           # ID → (原因, vslot)
    for path in cache.glob("*.missing"):
        found[int(path.name.split(".")[0])] = ("404", None)
    for path in cache.glob("*.json.gz"):
        item_id = int(path.name.split(".")[0]) if path.name[0].isdigit() else None
        if item_id is None or item_id in have:
            continue
        item = json.loads(gzip.decompress(path.read_bytes()))
        if avatar_mio.convert(item) is None:
            found[item_id] = ("none", avatar_mio.vslot(item))

    icons = read_cells(MIO / "icons.png", cell_count(MIO / "icons.png"))
    thumbs = read_cells(MIO / "thumbs.png", cell_count(MIO / "thumbs.png"))
    spots = catalog.setdefault("blankCells", {})
    for kind in BLANK_LABELS:                                # 兩種底圖各放一格，重跑時沿用
        if kind not in spots:
            icons.append(blank_cell(kind))
            thumbs.append(blank_cell(kind))
            spots[kind] = [len(icons) - 1, len(thumbs) - 1]
    counts: dict[str, int] = {}
    for item_id, (why, slot) in sorted(found.items()):
        name = (listing.get(item_id, {}).get("name") or "").strip()
        if not name:
            continue
        if avatar.is_face(item_id) or avatar.is_hair(item_id):
            kind = "face" if avatar.is_face(item_id) else "hair"
            label = avatar.style_name(name) if kind == "hair" else avatar_mio.face_style_name(name)
            catalog[kind][str(item_id)] = {"n": label, "t": spots[why][1], "x": why}
        else:
            category = avatar.CATEGORIES.get(f"{item_id:08d}"[1:4])
            if category is None:
                continue
            entry: dict = {"id": item_id, "n": name, "ic": spots[why][0], "x": why}
            if slot:
                entry["v"] = slot
            if category[0] == "weapon":
                entry["g"] = [30]                             # 網頁的武器類型選單要有一個；反正沒有圖
            catalog["items"].setdefault(category[0], []).append(entry)
            catalog["items"][category[0]].sort(key=lambda e: e["id"])
        counts[why] = counts.get(why, 0) + 1
    write_cells(MIO / "icons.png", icons)
    write_cells(MIO / "thumbs.png", thumbs)
    (MIO / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"沒有圖、用替代底圖列出來的：io 沒有圖 {counts.get('none', 0)} 件、io 回 404 {counts.get('404', 0)} 件", file=sys.stderr)
    return 0


# ---------- 合併 ----------

STATE = MIO / "merged.json"
SHEET = 448                     # 切段的格數：8 列（288 像素高），一段 WebP 一兩百 KB


def _split_one(png_str: str) -> None:
    from PIL import Image

    png = Path(png_str)
    height = SHEET // COLS * CELL
    for stale in DIR.glob(f"{png.stem}.*.webp"):
        stale.unlink()
    sheet = Image.open(png).convert("RGBA")
    for part in range(-(-sheet.height // height)):
        sheet.crop((0, part * height, sheet.width, min(sheet.height, (part + 1) * height))).save(
            DIR / f"{png.stem}.{part}.webp", "WEBP", lossless=True, quality=100, method=6)


def split_sheets(index: dict) -> None:
    """圖示與髮型、臉型縮圖的整張 PNG 切成一段段 WebP（``icons.3.webp``：第 3 段，``SHEET`` 格一段），
    ``avatar.json`` 記 ``sheet``。網頁清單只載捲到的那幾段，不用先等整張幾 MB 的圖；整張 PNG 留在 repo
    給下次合併用，不發布（``publish_avatar.py`` 跳過 PNG）。"""
    pngs = [str(p) for p in sorted(DIR.glob("*.png"))]
    with ProcessPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 1)) as pool:
        list(pool.map(_split_one, pngs))
    index["sheet"] = SHEET


EFFECTS = WEB / "avatar-effects.json"


def merge_effects() -> None:
    """io 補的特效定位（``catalog.json`` 的 ``fx``）併進 ``web/avatar-effects.json``；客戶端有的那件以客戶端為準。
    ``scripts/export_avatar_effects.py`` 從客戶端重寫這個檔之後也會叫這段。"""
    if not (MIO / "catalog.json").exists() or not EFFECTS.exists():
        return
    fx = json.loads((MIO / "catalog.json").read_text(encoding="utf-8")).get("fx") or {}
    data = json.loads(EFFECTS.read_text(encoding="utf-8"))
    index = json.loads(OUT.read_text(encoding="utf-8"))
    client = {i for name, entries in index["packs"] if not name.startswith(PREFIX) for i, _, _ in entries}
    # 上次併進來的（在 fx 裡、客戶端沒有的）先拿掉，再照這次的 fx 加
    merged = {k: v for k, v in data.items() if k not in fx or int(k) in client}
    merged.update({k: v for k, v in fx.items() if int(k) not in client})
    EFFECTS.write_text(json.dumps(dict(sorted(merged.items(), key=lambda kv: int(kv[0]))), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def merge() -> int:
    """把 ``web/avatar-mio/`` 併進 ``web/avatar.json``。可以重複跑：上一次併進去的先拿掉再併。

    ``merged.json`` 記合併前各張圖集有幾格、款式有幾款與合併後 ``avatar.json`` 的雜湊；``avatar.json`` 的雜湊對得上，
    表示是上次併過的那份，先退回合併前；對不上（客戶端剛重新匯出）就當作乾淨的。"""
    if not (MIO / "catalog.json").exists():
        index = json.loads(OUT.read_text(encoding="utf-8"))
        split_sheets(index)
        OUT.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return 0
    catalog = json.loads((MIO / "catalog.json").read_text(encoding="utf-8"))
    text = OUT.read_text(encoding="utf-8")
    index = json.loads(text)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else None
    if state and state.get("hash") == hashlib.sha1(text.encode("utf-8")).hexdigest():
        index = unmerge(index, state, catalog)
        icon_base, style_base = state["icons"], state["styles"]
    else:
        icon_base = cell_count(DIR / "icons.png")
        style_base = {kind: len(index[kind]) for kind in ("hair", "face")}
        state = None

    # 時裝：客戶端沒有的才加；圖示接在客戶端圖示的後面
    have = {e["id"] for v in index["items"].values() for e in v}
    mio_icons = read_cells(MIO / "icons.png", cell_count(MIO / "icons.png"))
    cells = read_cells(DIR / "icons.png", icon_base)
    added_items = 0
    blank: set[int] = set()                     # 列得出來、沒有圖可畫的（替代底圖），網頁不去抓
    for key, entries in catalog["items"].items():
        target = index["items"].setdefault(key, [])
        for entry in entries:
            if entry["id"] in have:
                continue
            entry = dict(entry)
            if entry.get("ic") is not None:
                cells.append(mio_icons[entry["ic"]])
                entry["ic"] = len(cells) - 1
            target.append(entry)
            added_items += 1
            if "x" in entry:
                blank.add(entry["id"])
        target.sort(key=lambda e: e["id"])
    write_cells(DIR / "icons.png", cells)

    # 髮型、臉型：同一款加顏色，新款接在後面；縮圖每個顏色一張圖集，同一款在每張的格子一樣
    mio_thumbs = read_cells(MIO / "thumbs.png", cell_count(MIO / "thumbs.png"))
    added_styles = {}
    for kind, key, color in (("hair", lambda i: i // 10, lambda i: i % 10), ("face", lambda i: (i // 1000, i % 100), lambda i: i // 100 % 10)):
        styles = index[kind]
        extra = {int(i): e["n"] for i, e in catalog[kind].items()}
        added, fresh = avatar_mio.merge_styles(styles, extra, key, color)
        next_ic = max([s["ic"] for s in styles if s.get("ic") is not None] + [-1]) + 1
        for position in sorted({p for p, _ in fresh}):
            if styles[position].get("ic") is None:
                styles[position]["ic"] = next_ic
                next_ic += 1
        colors = sorted({c for s in styles for c in s["c"]}, key=int)
        sheets = {c: read_cells(DIR / f"{kind}{c}.png", next_ic) for c in colors}
        for position, item in added + fresh:
            entry = catalog[kind][str(item)]
            if "x" in entry:
                blank.add(item)
            if entry.get("t") is not None:
                sheets[str(color(item))][styles[position]["ic"]] = mio_thumbs[entry["t"]]
        for c, cells_of in sheets.items():
            write_cells(DIR / f"{kind}{c}.png", cells_of)
        added_styles[kind] = (len(added) + len(fresh), len(styles) - style_base[kind])

    # 包：放在客戶端的包前面，網頁照順序讀、後面的蓋前面的，同一件客戶端有的就用客戶端的
    index["packs"] = [*catalog["packs"], *[p for p in index["packs"] if not p[0].startswith(PREFIX)]]
    index["blank"] = sorted(blank)
    merge_effects()
    split_sheets(index)
    text = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
    OUT.write_text(text, encoding="utf-8")
    STATE.write_text(json.dumps({"hash": hashlib.sha1(text.encode("utf-8")).hexdigest(), "icons": icon_base, "styles": style_base}), encoding="utf-8")
    print(f"併進 {OUT.name}：時裝 {added_items} 件；髮型 {added_styles['hair'][0]} 個顏色（新款 {added_styles['hair'][1]}）；"
          f"臉型 {added_styles['face'][0]} 個顏色（新款 {added_styles['face'][1]}）", file=sys.stderr)
    return 0


def unmerge(index: dict, state: dict, catalog: dict) -> dict:
    """退回上次合併前：拿掉 io 的時裝、顏色、新款與包（圖集在 merge 裡照記下的格數截掉）。"""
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
    return index


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--region", default="TWMS")
    parser.add_argument("--version", default="256")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--merge-only", action="store_true", help="只合併，不用原始資料")
    parser.add_argument("--placeholders", action="store_true", help="只重做沒有圖的那幾件（替代底圖）再合併，不重新轉檔")
    args = parser.parse_args()
    if args.placeholders:
        if placeholders(args.region, args.version):
            return 1
    elif not args.merge_only and build(args.region, args.version, args.workers):
        return 1
    return merge()


if __name__ == "__main__":
    sys.exit(main())
