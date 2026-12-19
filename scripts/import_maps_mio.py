"""從 maplestory.io 補客戶端匯不出來的地圖（目前是殘暴炎魔那一串），併進各份圖鑑。

2026-12-17 改版後客戶端的資料檔全部加密，``export_*.py`` 讀不到；已經開放、圖鑑卻還沒有的地圖改從
maplestory.io 補：怪、NPC、傳送點、小地圖用 GMS/83（數值跟本地圖鑑幾乎一樣），中文地名用 TWMS 256 的地圖清單。
io 的資料轉成跟客戶端 WZJS 一樣的樹，交給 ``worldbook.build_maps`` 算，欄位就跟匯出的一樣。io 沒有的欄位：
``limit`` 一律 0、``desc`` 空字串、重生秒數（``mobTime``）沒有。

改這些檔：

- ``web/mapbook.json``：加上 ``MAPS`` 列的地圖（多一個 ``"src": "mio"`` 標記）；有傳送點通到它們的舊地圖
  重算 ``to``／``away`` 與小地圖上的傳送點。
- ``web/minimaps/<id>.png``：io 給的小地圖。
- ``web/npcbook.json``：站在這些地圖上的 NPC，``maps`` 加上、``away`` 扣掉。
- ``web/monsterbook.json``：會在這些地圖生成的怪，``spawn`` 加上；``SUMMONED`` 是召喚出來打的 BOSS（地圖資料裡沒有
  生成點），直接寫進那張地圖的怪物清單與牠們的 ``spawn``。
- ``web/mapvocab.json``：地圖字庫加上這些地名，練功時才認得出這些地圖。
- ``web/worldmap.json``：補的紫色節點（有 ``via`` 的）拿掉重算。
- ``server/names.json``：後端的合法地圖名稱，要跟 ``app.py`` 一起部署。

可以重跑：帶 ``mio`` 標記的地圖每次重做；哪天客戶端匯得出同一張地圖（沒有標記），就以客戶端的為準不動它。
抓過的存在 ``.cache/mio/maps/``，不會再抓。maplestory.io 是別人免費提供的服務：單線、每次間隔 1 秒、
429／5xx 退避重試最多 4 次、一次最多抓 ``MAX_REQUESTS`` 個。

用法：``python scripts/import_maps_mio.py``
"""

from __future__ import annotations

import base64
import io
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from mapleexp import worldbook, worldmap  # noqa: E402

import export_server_names  # noqa: E402

API = "https://maplestory.io/api"
DATA_REGION, DATA_VERSION = "GMS", "83"
NAME_REGION, NAME_VERSION = "TWMS", "256"
CACHE = ROOT / ".cache" / "mio" / "maps"
WEB = ROOT / "web"
TIMEOUT = 120
RETRIES = 4
PAUSE = 1.0
MAX_REQUESTS = 120
MARK = "mio"

# 殘暴炎魔：廢棄礦坑深處到祭壇入口、阿杜比斯的三個任務、祭壇
MAPS = [
    211041900, 211042000, 211042100, 211042101, 211042200, 211042300, 211042400,
    280010000, 280010010, 280010011, 280010020, 280010030, 280010031, 280010040, 280010041, 280010050, 280010060,
    280010070, 280010071, 280010080, 280010081, 280010090, 280010091, 280010100, 280010101, 280010110, 280010120,
    280010130, 280010140, 280010150, 280011000, 280011001, 280011002, 280011003, 280011004, 280011005, 280011006,
    280020000, 280020001, 280030000, 280090000,
]
# TWMS 256 的名字跟經典版對不上的：那時祭壇已經改給混沌殘暴炎魔用
NAME_FIX = {280030000: ("最後的任務", "殘暴炎魔的祭壇")}
# 召喚出來打的 BOSS：地圖資料裡沒有生成點。殘暴炎魔三個階段與八隻手臂
SUMMONED = {280030000: list(range(8800000, 8800011))}

_requests = 0


def fetch(url: str) -> bytes:
    """抓一個網址；429／5xx 退避重試，其他錯誤直接丟出去。"""
    global _requests
    for attempt in range(RETRIES):
        if _requests >= MAX_REQUESTS:
            raise RuntimeError(f"這次已經抓了 {MAX_REQUESTS} 個，先停下來")
        _requests += 1
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "book-import/1.0"}), timeout=TIMEOUT) as res:
                body = res.read()
            time.sleep(PAUSE)
            return body
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500 or attempt == RETRIES - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == RETRIES - 1:
                raise
        time.sleep(PAUSE * 4 * (attempt + 1))
    raise RuntimeError("到不了這裡")


def cached(name: str, url: str) -> bytes:
    path = CACHE / name
    if not path.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fetch(url))
    return path.read_bytes()


def map_data(map_id: int) -> dict:
    """io 的一張地圖。清單裡偶爾夾著 null（解不出來的傳送點），先濾掉。"""
    data = json.loads(cached(f"gms-{map_id}.json", f"{API}/{DATA_REGION}/{DATA_VERSION}/map/{map_id}"))
    if not isinstance(data, dict):
        raise ValueError(f"maplestory.io 沒有地圖 {map_id}")
    for key in ("portals", "mobs", "npcs"):
        data[key] = [entry for entry in data.get(key) or [] if isinstance(entry, dict)]
    return data


def twms_names() -> dict[int, tuple[str, str]]:
    listing = json.loads(cached("list-TWMS.json", f"{API}/{NAME_REGION}/{NAME_VERSION}/map"))
    names = {m["id"]: (str(m.get("streetName") or "").strip(), str(m.get("name") or "").strip()) for m in listing}
    names.update(NAME_FIX)
    return names


def to_tree(data: dict) -> dict:
    """io 的地圖 → 客戶端 WZJS 那種樹（只有 ``worldbook`` 會讀的欄位）。"""
    life: dict[str, dict] = {}
    for kind, key in (("m", "mobs"), ("n", "npcs")):
        for entry in data.get(key) or []:
            life[str(len(life))] = {"type": kind, "id": str(entry["id"]), "x": entry.get("x"), "cy": entry.get("y"),
                                    **({"hide": 1} if entry.get("hidden") else {})}
    portal = {str(i): {"tm": p.get("toMap"), "x": p.get("x"), "y": p.get("y")} for i, p in enumerate(data.get("portals") or [])}
    tree = {"info": {"returnMap": data.get("returnMap"), "town": 1 if data.get("isTown") else 0,
                     "bgm": data.get("backgroundMusic") or "", "mapMark": data.get("mapMark") or ""},
            "life": life, "portal": portal}
    mini = data.get("miniMap") or {}
    if mini.get("canvas"):
        tree["miniMap"] = {"width": mini.get("width"), "height": mini.get("height"), "centerX": mini.get("centerX"),
                           "centerY": mini.get("centerY"), "mag": mini.get("magnification")}
    return tree


def save_minimap(map_id: int, data: dict, entry: dict) -> None:
    """小地圖存成 PNG，``mini`` 的尺寸以實際的圖為準（跟 ``export_worldbook`` 一樣）。"""
    from PIL import Image

    image = Image.open(io.BytesIO(base64.b64decode(data["miniMap"]["canvas"]))).convert("RGBA")
    image.save(WEB / "minimaps" / f"{map_id}.png", optimize=True)
    entry["mini"]["w"], entry["mini"]["h"] = image.size


def load(name: str):
    return json.loads((WEB / name).read_text(encoding="utf-8"))


def main() -> int:
    book = load("mapbook.json")
    kept = [m for m in book["maps"] if m.get("src") != MARK]
    client = {m["id"] for m in kept}
    wanted = [i for i in MAPS if i not in client]
    if not wanted:
        print("要補的地圖客戶端都有了，沒有東西要補。")
    names = twms_names()
    missing = [i for i in wanted if not names.get(i, ("", ""))[1]]
    if missing:
        print(f"TWMS {NAME_VERSION} 沒有這些地圖的名字：{missing}", file=sys.stderr)
        return 1
    raw = {i: map_data(i) for i in wanted}
    shipped = client | set(wanted)

    # 有傳送點通到新地圖的舊地圖：它們的 to／away 與小地圖上的傳送點要重算
    neighbours = sorted({p.get("toMap") for d in raw.values() for p in d.get("portals") or []} & client)
    raw_near = {i: map_data(i) for i in neighbours}

    fields = {str(i): to_tree(d) for i, d in raw.items()}
    table = {str(i): {"streetName": names[i][0], "mapName": names[i][1]} for i in wanted}
    _, by_map = worldbook.placements(fields, shipped)
    npcs = load("npcbook.json")
    known_npcs = {n["id"] for n in npcs["npcs"]}
    by_map = {i: [n for n in ids if n in known_npcs] for i, ids in by_map.items()}
    monsters = load("monsterbook.json")
    known_mobs = {m["id"] for m in monsters["mobs"]}

    added = worldbook.build_maps(fields, table, shipped, by_map)
    for entry in added:
        entry["mobs"] = sorted([m for m in entry["mobs"] if m[0] in known_mobs]
                               + [[mob, 1] for mob in SUMMONED.get(entry["id"], []) if mob in known_mobs])
        if "mini" in entry:
            entry["mini"]["npcs"] = [n for n in entry["mini"]["npcs"] if n[0] in known_npcs]
            save_minimap(entry["id"], raw[entry["id"]], entry)
        entry["src"] = MARK

    by_id = {m["id"]: m for m in kept}
    for i, data in raw_near.items():
        tree, old = to_tree(data), by_id[i]
        fresh = worldbook.build_maps({str(i): tree}, {str(i): {"mapName": old["name"]}}, shipped, {})[0]
        old["to"], old["away"] = fresh["to"], fresh["away"]
        mini = worldbook.build_minimap({**tree, "miniMap": {"width": 1, "height": 1, "centerX": 0, "centerY": 0, "mag": 0}}, i, shipped)
        # 位置照客戶端匯出的不動，只把原本不知道通到哪（0）的傳送點照順序填上目標；數量對不上就不碰
        if "mini" in old and mini and len(mini["portals"]) == len(old["mini"]["portals"]):
            for mine, theirs in zip(old["mini"]["portals"], mini["portals"]):
                if mine[0] == 0:
                    mine[0] = theirs[0]

    book["maps"] = sorted(kept + added, key=lambda m: m["id"])
    worldbook.dump(book, WEB / "mapbook.json")
    new_ids = {m["id"] for m in added}

    # NPC：maps 是站著牠的有資料的地圖，away 是沒資料的地圖數
    for npc in npcs["npcs"]:
        here = sorted(i for i in new_ids if npc["id"] in by_map.get(i, []))
        before = set(npc["maps"])
        npc["maps"] = sorted(before | set(here))
        npc["away"] = max(0, npc["away"] - len(set(here) - before))
    worldbook.dump(npcs, WEB / "npcbook.json")

    # 怪：spawn 是現在真的會出現的地圖
    spawn: dict[int, set[int]] = {}
    for entry in added:
        for mob in entry["mobs"]:
            spawn.setdefault(mob[0], set()).add(entry["id"])
    for mob in monsters["mobs"]:
        if mob["id"] in spawn:
            mob["spawn"] = sorted(set(mob["spawn"]) | spawn[mob["id"]])
    worldbook.dump(monsters, WEB / "monsterbook.json")

    # 地圖字庫：照地圖 ID 插進去
    vocab = [row for row in load("mapvocab.json") if int(row[0]) not in new_ids]
    vocab += [[str(m["id"]), m["street"], m["name"]] for m in added]
    vocab.sort(key=lambda row: int(row[0]))
    worldbook.dump(vocab, WEB / "mapvocab.json")

    # 世界地圖：補的節點（有 via）拿掉，照新的地圖圖鑑重算
    world = load("worldmap.json")
    for w in world["worlds"]:
        w["nodes"] = [n for n in w["nodes"] if "via" not in n]
    inferred = worldmap.add_inferred(world, book["maps"])
    worldbook.dump(world, WEB / "worldmap.json")

    export_server_names.OUT.write_bytes(export_server_names.render(export_server_names.build()).encode("utf-8"))   # server/** 是 LF

    print(f"補了 {len(added)} 張地圖（{sum('mini' in m for m in added)} 張有小地圖），重算 {len(raw_near)} 張相鄰的舊地圖，"
          f"世界地圖補 {inferred} 個節點；這次對 maplestory.io 發了 {_requests} 個請求。")
    for m in added:
        print(f"  {m['id']} {m['street']}｜{m['name']}：怪 {len(m['mobs'])}、NPC {len(m['npcs'])}、通往 {len(m['to'])} 張")
    return 0


if __name__ == "__main__":
    sys.exit(main())
