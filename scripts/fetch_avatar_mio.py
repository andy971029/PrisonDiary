"""從 maplestory.io 抓時裝的部位資料（每件一個 JSON，圖內嵌成 base64），存在 ``.cache/mio/<地區>-<版本>/``。

``scripts/import_avatar_mio.py`` 讀這些轉成紙娃娃的格式。抓過的不再抓，中斷了重跑就會接著抓。
maplestory.io 是別人免費提供的服務：預設同時只開 2 條連線、每條抓完停一下，遇到 429／5xx 退避重試，
失敗的記在 ``failed.json``，不會無限重試。

用法：``python scripts/fetch_avatar_mio.py [ID 清單.json] [--region TWMS --version 256 --workers 2]``
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "https://maplestory.io/api"
TIMEOUT = 120
RETRIES = 4
PAUSE = 0.5


def cache_dir(region: str, version: str) -> Path:
    return ROOT / ".cache" / "mio" / f"{region}-{version}"


def load_list(cache: Path, region: str, version: str) -> list[dict]:
    """io 的道具清單（ID、名稱、分類、是不是現金道具），沒抓過就抓一次存著。"""
    path = cache / "_items.json.gz"
    if not path.exists():
        body = fetch_one(f"{API}/{region}/{version}/item")
        path.write_bytes(gzip.compress(body or b"[]"))
    return json.loads(gzip.decompress(path.read_bytes()))


def missing_ids(listing: list[dict]) -> list[int]:
    """紙娃娃（``web/avatar.json``）還沒有的：有名字的髮型、臉型，與紙娃娃有分類的現金時裝。"""
    sys.path.insert(0, str(ROOT / "src"))
    from mapleexp import avatar

    index = json.loads((ROOT / "web" / "avatar.json").read_text(encoding="utf-8"))
    have = {e["id"] for v in index["items"].values() for e in v}
    have |= {int(i) for kind in ("hair", "face") for s in index[kind] for i in s["c"].values()}
    out = []
    for x in listing:
        item, kind = x.get("id"), (x.get("typeInfo") or {}).get("subCategory")
        if not isinstance(item, int) or item in have or not (x.get("name") or "").strip():
            continue
        if (kind == "Hair" and 30000 <= item < 50000) or (kind == "Face" and 20000 <= item < 30000) or (
                x.get("isCash") and 1000000 <= item < 1800000 and f"{item:08d}"[1:4] in avatar.CATEGORIES):
            out.append(item)
    return sorted(out)


def fetch_one(url: str) -> bytes | None:
    """抓一件；404 回 None（io 沒這件），其他錯誤退避重試，還是失敗就丟例外。"""
    delay = 5.0
    for attempt in range(RETRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "avatar-data-fetch/1.0", "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            if attempt == RETRIES or (error.code != 429 and error.code < 500):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            if attempt == RETRIES:
                raise
        time.sleep(delay)
        delay *= 2
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("ids", type=Path, nargs="?", help="ID 清單（JSON 陣列）；不給就抓紙娃娃還沒有的全部")
    parser.add_argument("--region", default="TWMS")
    parser.add_argument("--version", default="256")
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    out = cache_dir(args.region, args.version)
    out.mkdir(parents=True, exist_ok=True)
    if args.ids:
        ids = [int(i) for i in json.loads(args.ids.read_text(encoding="utf-8"))]
    else:
        ids = missing_ids(load_list(out, args.region, args.version))
    todo = [i for i in ids if not (out / f"{i}.json.gz").exists() and not (out / f"{i}.missing").exists()]
    print(f"共 {len(ids)} 件，已抓 {len(ids) - len(todo)}，這次要抓 {len(todo)}", flush=True)
    failed: dict[int, str] = {}
    lock = threading.Lock()
    done = [0, 0]   # 件數、位元組
    started = time.time()

    def work(item: int) -> None:
        try:
            body = fetch_one(f"{API}/{args.region}/{args.version}/item/{item}")
        except Exception as error:  # noqa: BLE001 — 記下來，最後一起報
            with lock:
                failed[item] = repr(error)[:200]
            return
        if body is None:
            (out / f"{item}.missing").write_text("", encoding="utf-8")
        else:
            json.loads(body)            # 壞掉的不要存
            tmp = out / f"{item}.json.gz.tmp"
            tmp.write_bytes(gzip.compress(body, 6))
            tmp.replace(out / f"{item}.json.gz")
        with lock:
            done[0] += 1
            done[1] += len(body or b"")
            if done[0] % 200 == 0:
                rate = done[0] / (time.time() - started)
                print(f"  {done[0]}/{len(todo)}，{done[1] / 1048576:.0f} MB，"
                      f"剩約 {(len(todo) - done[0]) / rate / 60:.0f} 分鐘，失敗 {len(failed)}", flush=True)
        time.sleep(PAUSE)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(work, todo))
    (out / "failed.json").write_text(json.dumps(failed, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成：抓了 {done[0] - len(failed)} 件、{done[1] / 1048576:.0f} MB，失敗 {len(failed)} 件（見 failed.json）", flush=True)
    return 0 if not failed else 2


if __name__ == "__main__":
    sys.exit(main())
