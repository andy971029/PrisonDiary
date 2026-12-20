"""後端的當期活動（/api/events）：從官網導覽列一路找到機率頁、解析表格、快取與抓不到時的處理。

tests/data/events/ 是 2026/12/17 那期官網的實際回應（導覽列資料檔與四頁 GetDetail）。"""

from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import app  # noqa: E402

DATA = Path(__file__).resolve().parent / "data" / "events"


class FakeSite:
    """照網址回 tests/data/events 裡的檔案，記下打了哪些網址。"""

    def __init__(self, navbar: bool = True, broken: bool = False) -> None:
        self.calls: list[str] = []
        self.navbar = navbar
        self.broken = broken

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if self.broken:
            raise OSError("連不上")
        if url == app.EVENT_NAVBAR:
            if not self.navbar:
                raise OSError("導覽列不見了")
            return (DATA / "navbarData.js").read_bytes()
        ad_id = url.rsplit("=", 1)[1]
        path = DATA / f"d{ad_id}.json"
        if not path.exists():
            raise OSError(f"沒有 {ad_id}")
        return path.read_bytes()


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class ParseTest(unittest.TestCase):
    def detail(self, ad_id: int) -> dict:
        return json.loads((DATA / f"d{ad_id}.json").read_text(encoding="utf-8"))["data"]

    def test_royal_splits_hair_and_face(self):
        out = app.parse_event_page(self.detail(18938), "royal")
        self.assertEqual(set(out), {"hair", "face"})
        self.assertEqual(len(out["hair"]["names"]), 24)
        self.assertIn("黑色守護髮型", out["hair"]["names"])
        self.assertIn("黑色率性小包造型", out["hair"]["names"])
        self.assertIn("陽光男臉型", out["face"]["names"])
        self.assertIn("高傲精靈臉型", out["face"]["names"])
        self.assertNotIn("名稱", out["hair"]["names"])
        self.assertEqual(out["hair"]["period"], "2026/12/17(四)維護後~2026/12/30(三)23:59")

    def test_royal_records_male_and_female_sections(self):
        out = app.parse_event_page(self.detail(18938), "royal")
        hair, face = out["hair"]["sex"], out["face"]["sex"]
        self.assertEqual(hair["黑色守護髮型"], [0])
        self.assertEqual(hair["黑色森林系造型"], [1])
        self.assertEqual(face["陽光男臉型"], [0])
        self.assertEqual(face["陽光女臉型"], [1])
        self.assertEqual(face["泉水臉型"], [0, 1])          # 男女兩段都有
        self.assertEqual(set(hair), set(out["hair"]["names"]))
        comet = app.parse_event_page(self.detail(18945), "comet")
        self.assertNotIn("sex", comet["shiny"])

    def test_comet_splits_shiny_and_bright(self):
        out = app.parse_event_page(self.detail(18945), "comet")
        self.assertEqual(set(out), {"shiny", "bright"})
        shiny, bright = out["shiny"]["names"], out["bright"]["names"]
        self.assertIn("聖誕兔帽子", shiny)
        self.assertIn("暖暖毛線兔兔大衣(女)", shiny)      # 機率格跟上一列合併的那件也要算
        self.assertIn("花束", shiny)
        self.assertIn("血腥守護者帽", bright)
        self.assertIn("蜘蛛聊天戒指", bright)
        self.assertNotIn("血腥守護者帽", shiny)
        for names in (shiny, bright):
            self.assertFalse([n for n in names if n in "SABC" or n.endswith("%") or n.startswith("*")], names)
        self.assertEqual(out["bright"]["period"], "2026/12/17(四)維護後~2027/1/7(四)維護前")

    def test_merchant_reads_three_column_table(self):
        out = app.parse_event_page(self.detail(20352), "merchant")
        names = out["merchant"]["names"]
        self.assertEqual(len(names), 261)
        self.assertIn("關羽盔甲", names)
        self.assertIn("鈴鐺套裝 粉紅色", names)
        self.assertNotIn("道具名稱", names)

    def test_event_id_only_follows_the_event_site(self):
        self.assertEqual(app._event_id("https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=18938"), 18938)
        self.assertIsNone(app._event_id("https://evil.example/EventAd/EventAd?eventAdId=18938"))
        self.assertIsNone(app._event_id("http://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=1"))
        self.assertIsNone(app._event_id("https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=x"))


class FeedTest(unittest.TestCase):
    def test_finds_pages_by_name_and_caches(self):
        site, clock = FakeSite(), Clock()
        feed = app.EventFeed(fetch=site, clock=clock)
        data = feed.get()
        self.assertEqual(set(data["groups"]), {"hair", "face", "shiny", "bright", "merchant"})
        self.assertTrue(data["groups"]["merchant"]["url"].endswith("eventAdId=20352"))
        self.assertLessEqual(len(site.calls), 6)
        first = len(site.calls)
        clock.now += app.EVENT_TTL - 1
        self.assertIs(feed.get(), data)
        self.assertEqual(len(site.calls), first)
        clock.now += 2
        feed.get()
        self.assertGreater(len(site.calls), first)

    def test_falls_back_to_known_index_without_navbar(self):
        feed = app.EventFeed(fetch=FakeSite(navbar=False), clock=Clock())
        self.assertIn("bright", feed.get()["groups"])

    def test_keeps_old_data_and_waits_after_failure(self):
        site, clock = FakeSite(), Clock()
        feed = app.EventFeed(fetch=site, clock=clock)
        data = feed.get()
        site.broken = True
        clock.now += app.EVENT_TTL + 1
        self.assertIs(feed.get(), data)
        calls = len(site.calls)
        clock.now += 60
        self.assertIs(feed.get(), data)
        self.assertEqual(len(site.calls), calls)        # 失敗後 EVENT_RETRY 內不再去官網
        clock.now += app.EVENT_RETRY
        feed.get()
        self.assertGreater(len(site.calls), calls)

    def test_nothing_yet_returns_none(self):
        self.assertIsNone(app.EventFeed(fetch=FakeSite(broken=True), clock=Clock()).get())


class HttpTest(unittest.TestCase):
    def serve(self, site: FakeSite) -> str:
        store = app.Store(":memory:")
        server = app.make_server("127.0.0.1", 0, store, app.RateLimiter(limit=1000),
                                 events=app.EventFeed(fetch=site, clock=Clock()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_events_endpoint(self):
        base = self.serve(FakeSite())
        with urllib.request.urlopen(base + "/api/events") as res:
            self.assertEqual(res.headers["Access-Control-Allow-Origin"], "*")
            data = json.loads(res.read())
        self.assertIn("黑色守護髮型", data["groups"]["hair"]["names"])

    def test_events_endpoint_unavailable(self):
        base = self.serve(FakeSite(broken=True))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(base + "/api/events")
        self.assertEqual(caught.exception.code, 503)


if __name__ == "__main__":
    unittest.main()
