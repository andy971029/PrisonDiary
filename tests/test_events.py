"""後端的當期活動（/api/events）：從官網導覽列一路找到機率頁、解析表格、快取與抓不到時的處理。

tests/data/events/ 是 2026/12/17 那期官網的實際回應（導覽列資料檔與四頁 GetDetail），
d20622 是 2027/1/1 開始的新年祈願星。"""

from __future__ import annotations

import datetime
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


TW = datetime.timezone(datetime.timedelta(hours=8))


def tw(*args) -> float:
    return datetime.datetime(*args, tzinfo=TW).timestamp()


class Clock:
    def __init__(self) -> None:
        self.now = tw(2026, 12, 20, 10, 0)       # 台灣時間早上十點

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

    def test_wish_skips_guaranteed_rate_column(self):
        out = app.parse_event_page(self.detail(20622), "wish")
        self.assertEqual(set(out), {"wish"})
        names = out["wish"]["names"]
        self.assertEqual(names[0], "黑暗的氣息")
        self.assertIn("紳士山茶花(女)", names)          # 機率格跟上一列合併
        self.assertIn("紫兔寶寶睡襪", names)
        self.assertNotIn("保證流星機率", names)
        self.assertNotIn("-", names)                    # 沒有保證機率的格子，不是道具
        self.assertEqual(out["wish"]["period"], "2027/1/1(五)00:00~2027/1/21(四)維護前")

    def test_event_id_only_follows_the_event_site(self):
        self.assertEqual(app._event_id("https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=18938"), 18938)
        self.assertIsNone(app._event_id("https://evil.example/EventAd/EventAd?eventAdId=18938"))
        self.assertIsNone(app._event_id("http://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=1"))
        self.assertIsNone(app._event_id("https://maplestoryclassic-event.beanfun.com/EventAd/EventAd?eventAdId=x"))


class FeedTest(unittest.TestCase):
    def test_boundary_is_four_pm_taiwan_time(self):
        self.assertEqual(app.event_boundary(tw(2026, 12, 20, 10, 0)), tw(2026, 12, 19, 16, 0))
        self.assertEqual(app.event_boundary(tw(2026, 12, 20, 16, 0)), tw(2026, 12, 20, 16, 0))
        self.assertEqual(app.event_boundary(tw(2026, 12, 20, 23, 59)), tw(2026, 12, 20, 16, 0))
        self.assertEqual(app.event_boundary(tw(2026, 12, 21, 0, 30)), tw(2026, 12, 20, 16, 0))

    def test_finds_pages_by_name_and_refreshes_after_four_pm(self):
        site, clock = FakeSite(), Clock()
        feed = app.EventFeed(fetch=site, clock=clock)
        data = feed.get()
        self.assertEqual(set(data["groups"]), {"hair", "face", "shiny", "bright", "merchant"})
        self.assertTrue(data["groups"]["merchant"]["url"].endswith("eventAdId=20352"))
        self.assertLessEqual(len(site.calls), 6)
        first = len(site.calls)
        clock.now = tw(2026, 12, 20, 15, 59)
        self.assertIs(feed.get(), data)
        self.assertEqual(len(site.calls), first)
        clock.now = tw(2026, 12, 20, 16, 1)
        feed.get()
        second = len(site.calls)
        self.assertGreater(second, first)
        clock.now = tw(2026, 12, 21, 9, 0)          # 隔天早上還是昨天 16:00 後抓的那份
        feed.get()
        self.assertEqual(len(site.calls), second)

    def test_finds_wish_page_when_the_site_lists_it(self):
        site = FakeSite()

        def fetch(url: str) -> bytes:
            raw = site(url)
            if url.endswith(f"={app.EVENT_INDEX_ID}"):
                page = json.loads(raw)
                page["data"]["links"].append({"linkName": "新年祈願星", "linkType": "0",
                                              "linkUrl": f"{app.EVENT_SITE}/EventAd/EventAd?eventAdId=20622"})
                raw = json.dumps(page).encode("utf-8")
            return raw

        groups = app.EventFeed(fetch=fetch, clock=Clock()).get()["groups"]
        self.assertEqual(set(groups), {"hair", "face", "shiny", "bright", "merchant", "wish"})
        self.assertTrue(groups["wish"]["url"].endswith("eventAdId=20622"))
        self.assertLessEqual(len(site.calls), 7)

    def test_falls_back_to_known_index_without_navbar(self):
        feed = app.EventFeed(fetch=FakeSite(navbar=False), clock=Clock())
        self.assertIn("bright", feed.get()["groups"])

    def test_keeps_old_data_and_waits_after_failure(self):
        site, clock = FakeSite(), Clock()
        feed = app.EventFeed(fetch=site, clock=clock)
        data = feed.get()
        site.broken = True
        clock.now = tw(2026, 12, 20, 16, 5)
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


    def test_background_thread_keeps_going(self):
        site, clock = FakeSite(), Clock()
        feed = app.EventFeed(fetch=site, clock=clock)
        ticks = []

        def sleep(seconds):
            ticks.append(seconds)
            if len(ticks) == 1:
                site.broken = True                  # 出錯也不能讓執行緒停
                clock.now = tw(2026, 12, 20, 16, 1)
            elif len(ticks) == 3:
                raise SystemExit

        with self.assertRaises(SystemExit):
            feed.run(sleep=sleep)
        self.assertEqual(ticks, [app.EVENT_TICK] * 3)
        self.assertIsNotNone(feed.get())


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
