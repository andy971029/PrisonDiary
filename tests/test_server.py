"""後端（server/app.py）：紀錄的檢查、存取、排行榜，以及實際走一趟 HTTP。"""

from __future__ import annotations

import base64
import http.client
import json
import sys
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import app  # noqa: E402

NOW = 1_800_000_000_000
HOUR = 3_600_000


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"


def record(n: int, **over) -> dict:
    """網頁會上傳的一筆紀錄（camelCase），預設是一小時打 36 萬經驗。"""
    base = {
        "uid": uid(n), "character": "阿明", "job": "龍騎士", "level": 70,
        "mapId": "abc123", "mapName": "死亡森林", "startAt": NOW - HOUR, "endAt": NOW,
        "cumNet": 360_000, "activeSec": 3600, "idleSec": 0,
    }
    base.update(over)
    return base


# 測試用的名稱清單：比真的 names.json 小，地圖用好認的假名字；女神組隊任務那張是真的名字
PQ_MAP = "隱密之地 雅典娜禁地<倉庫>"
NAMES = app.Names(
    jobs=["龍騎士", "槍騎兵", "祭司", "法師"],
    maps=["死亡森林", "天空之塔", "姑姑鐘", "新地圖", PQ_MAP],
    no_board_maps=[PQ_MAP],
)


def make_store(path=":memory:", **kwargs):
    return app.Store(path, names=kwargs.pop("names", NAMES), **kwargs)


class ValidateTest(unittest.TestCase):
    def test_good_record_maps_to_columns(self):
        row = app.validate(record(1), NOW)
        self.assertEqual(row["uid"], uid(1))
        self.assertEqual((row["character"], row["job"], row["level"]), ("阿明", "龍騎士", 70))
        self.assertEqual((row["map_id"], row["map_name"]), ("abc123", "死亡森林"))
        self.assertEqual((row["cum_net"], row["active_sec"], row["idle_sec"]), (360_000, 3600.0, 0.0))

    def test_missing_optional_fields(self):
        row = app.validate(record(1, job=None, level=None, mapId="", mapName=None), NOW)
        self.assertEqual((row["job"], row["level"], row["map_id"], row["map_name"]), ("", None, "", ""))

    def test_rejects_bad_values(self):
        bad = [
            {"uid": "abc"}, {"uid": "ABCDEF12-0000-4000-8000-000000000001"}, {"uid": uid(1) + "\n"}, {"uid": None},
            {"character": ""}, {"character": "   "}, {"character": "x" * 25}, {"character": "a\nb"}, {"character": 5},
            {"level": 0}, {"level": 301}, {"level": 70.5}, {"level": "70"}, {"level": True},
            {"cumNet": 0}, {"cumNet": -5}, {"cumNet": 1e14}, {"cumNet": "9"}, {"cumNet": float("nan")},
            {"activeSec": -1}, {"activeSec": 599}, {"activeSec": 31 * 86400}, {"idleSec": None},
            {"startAt": 0}, {"endAt": NOW - 2 * HOUR}, {"endAt": NOW + 2 * app.DAY_MS},
            {"mapName": "x" * 49},
        ]
        for over in bad:
            with self.subTest(over=over), self.assertRaises(app.Invalid):
                app.validate(record(1, **over), NOW)
        for raw in (None, [], "x", 3):
            with self.subTest(raw=raw), self.assertRaises(app.Invalid):
                app.validate(raw, NOW)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(":memory:")
        self.addCleanup(self.store.close)

    def rows(self):
        return self.store._db.execute("SELECT uid, character, ip, received_at FROM records ORDER BY uid").fetchall()

    def test_add_keeps_ip_and_time(self):
        accepted, rejected, uncounted = self.store.add([record(1)], "203.0.113.9", NOW)
        self.assertEqual(uncounted, [])
        self.assertEqual((accepted, rejected), ([uid(1)], []))
        self.assertEqual(self.rows(), [(uid(1), "阿明", "203.0.113.9", NOW)])

    def test_same_uid_twice_is_one_record(self):
        self.store.add([record(1)], "203.0.113.9", NOW)
        # 重傳（上次的回應沒收到）：照樣回收下，但不多一筆、也不蓋掉原本的
        accepted, _, _ = self.store.add([record(1, cumNet=999, character="別人")], "198.51.100.1", NOW + 5)
        self.assertEqual(accepted, [uid(1)])
        self.assertEqual(self.rows(), [(uid(1), "阿明", "203.0.113.9", NOW)])

    def test_bad_ones_are_reported_good_ones_kept(self):
        accepted, rejected, _ = self.store.add([record(1), record(2, cumNet=-1), "x", record(3)], "::1", NOW)
        self.assertEqual(accepted, [uid(1), uid(3)])
        self.assertEqual([r["uid"] for r in rejected], [uid(2), None])
        self.assertTrue(all(r["reason"] for r in rejected))
        self.assertEqual(self.store.count(), 2)

    def test_short_records_kept_before_the_minimum_are_dropped_on_start(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "r.db"
        store = make_store(path)
        store.add([record(1), record(2)], "::1", NOW)
        # 門檻加上去以前收下的短紀錄：現在的 add 存不進這種的，直接改資料表模擬
        store._db.execute("UPDATE records SET active_sec = 599 WHERE uid = ?", (uid(2),))
        store._db.commit()
        store.close()
        store = make_store(path)
        self.addCleanup(store.close)
        self.assertEqual(store._db.execute("SELECT uid FROM records").fetchall(), [(uid(1),)])

    def test_coupon_seconds_are_kept_and_old_records_stay_unknown(self):
        self.store.add([record(1, boost15Sec=600, boost2Sec=1200.4), record(2),
                        record(3, boost15Sec=0, boost2Sec=9999)], "::1", NOW)
        rows = self.store._db.execute("SELECT uid, boost15_sec, boost2_sec FROM records ORDER BY uid").fetchall()
        # 舊版網頁沒傳是 NULL（不知道）；超過活躍時間的截到活躍時間
        self.assertEqual(rows, [(uid(1), 600.0, 1200.4), (uid(2), None, None), (uid(3), 0.0, 3600.0)])
        for bad in (-1, "10", True):
            _, rejected, _ = self.store.add([record(4, boost2Sec=bad)], "::1", NOW)
            self.assertEqual(len(rejected), 1, bad)

    def test_coupon_columns_are_added_to_an_old_database(self):
        import sqlite3
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "r.db"
        db = sqlite3.connect(path)
        db.executescript(app.SCHEMA)
        # 模擬 v0.55.0 以前的資料檔：拿掉這兩欄
        db.execute("ALTER TABLE records DROP COLUMN boost15_sec")
        db.execute("ALTER TABLE records DROP COLUMN boost2_sec")
        self.assertNotIn("boost2_sec", {r[1] for r in db.execute("PRAGMA table_info(records)")})
        db.close()
        store = make_store(path)
        self.addCleanup(store.close)
        store.add([record(1, boost2Sec=60)], "::1", NOW)
        self.assertEqual(store._db.execute("SELECT boost15_sec, boost2_sec FROM records").fetchall(), [(None, 60.0)])

    def test_prayer_seconds_are_kept_and_added_to_an_old_database(self):
        import sqlite3
        import tempfile

        self.store.add([record(1, prayerSec=1800.6), record(2), record(3, prayerSec=9999)], "::1", NOW)
        rows = self.store._db.execute("SELECT uid, prayer_sec FROM records ORDER BY uid").fetchall()
        # 舊版網頁沒傳是 NULL（不知道）；超過活躍時間的截到活躍時間
        self.assertEqual(rows, [(uid(1), 1800.6), (uid(2), None), (uid(3), 3600.0)])
        _, rejected, _ = self.store.add([record(4, prayerSec=-5)], "::1", NOW)
        self.assertEqual(len(rejected), 1)

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "r.db"
        db = sqlite3.connect(path)
        db.executescript(app.SCHEMA)
        db.execute("ALTER TABLE records DROP COLUMN prayer_sec")     # 模擬 v0.56.0 以前的資料檔
        db.close()
        store = make_store(path)
        self.addCleanup(store.close)
        store.add([record(1, prayerSec=60)], "::1", NOW)
        self.assertEqual(store._db.execute("SELECT prayer_sec FROM records").fetchall(), [(60.0,)])

    def test_full_store_refuses(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = make_store(Path(folder.name) / "r.db", max_bytes=0)
        self.addCleanup(store.close)
        with self.assertRaises(app.Full):
            store.add([record(1)], "::1", NOW)
        self.assertEqual(store.count(), 0)


class CountedTest(unittest.TestCase):
    """格式對的都收，但只有有等級、合法職業、合法地圖、不是女神組隊任務的才算排行榜。"""

    def setUp(self):
        self.store = make_store()
        self.addCleanup(self.store.close)

    def test_reasons(self):
        cases = {
            "": record(1),
            "沒有等級": record(2, level=None),
            "沒有職業": record(3, job=""),
            "職業不在清單裡": record(4, job="搶騎兵"),
            "沒有地圖名稱": record(5, mapName=""),
            "地圖不在清單裡": record(6, mapName="死亡森林林"),
            "女神組隊任務的地圖": record(7, mapName=PQ_MAP),
            "效率不合理（經驗值疑似讀錯）": record(8, cumNet=9_996_766_652, activeSec=8174),
        }
        accepted, rejected, uncounted = self.store.add(list(cases.values()), "::1", NOW)
        self.assertEqual((len(accepted), rejected), (8, []))
        self.assertEqual({u["uid"]: u["reason"] for u in uncounted},
                         {r["uid"]: why for why, r in cases.items() if why})
        self.assertEqual(self.store._db.execute("SELECT status FROM records ORDER BY uid").fetchall(),
                         [(why,) for why in cases])
        self.assertEqual((self.store.count(), self.store.count(counted=True)), (8, 1))

    def test_uncounted_records_stay_off_every_board(self):
        self.store.add([
            record(1, character="正常", cumNet=100_000),
            record(2, character="解任務", mapName=PQ_MAP, cumNet=9_000_000),
            record(3, character="正常", mapName=PQ_MAP, cumNet=9_000_000, level=99, job="祭司",
                   startAt=NOW - 3 * HOUR, endAt=NOW - 2 * HOUR),
            record(4, character="沒地圖", mapName="", cumNet=9_000_000),
        ], "::1", NOW)
        boards = self.store.boards(now_ms=NOW)
        for name in ("exp", "rate", "level"):
            with self.subTest(board=name):
                self.assertEqual([r["character"] for r in boards[name]], ["正常"])
        # 職業、等級也不從不算數的那幾段拿
        self.assertEqual((boards["exp"][0]["job"], boards["level"][0]["level"]), ("龍騎士", 70))
        self.assertEqual(boards["exp"][0]["exp"], 100_000)
        rows = self.store.training(now_ms=NOW)["rows"]
        self.assertEqual([r["mapName"] for r in rows], ["死亡森林"])

    def test_status_is_recomputed_on_start(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "r.db"
        store = make_store(path)
        store.add([record(1), record(2, mapName="姑姑鐘")], "::1", NOW)
        store.close()
        # 清單改了（姑姑鐘不算了）：重開時舊紀錄跟著改
        fewer = app.Names(NAMES.jobs, NAMES.maps, [*NAMES.no_board_maps, "姑姑鐘"])
        store = make_store(path, names=fewer)
        self.addCleanup(store.close)
        self.assertEqual(store._db.execute("SELECT uid, status FROM records ORDER BY uid").fetchall(),
                         [(uid(1), ""), (uid(2), "女神組隊任務的地圖")])

    def test_names_file_matches_its_sources(self):
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root / "scripts"))
        try:
            import export_server_names
        finally:
            sys.path.remove(str(root / "scripts"))
        data = export_server_names.build(root / "web")
        self.assertEqual((root / "server" / "names.json").read_text(encoding="utf-8"),
                         export_server_names.render(data),
                         "server/names.json 跟 mapvocab.json / mapbook.json / JOB_NAMES 對不上，重跑 scripts/export_server_names.py")
        names = app.Names.load()
        self.assertEqual(len(names.no_board_maps), 24)
        self.assertIn(PQ_MAP, names.no_board_maps)
        self.assertTrue(names.no_board_maps <= names.maps)
        self.assertIn("天空之城 紅光庭園 II", names.maps)
        self.assertIn("魔導士(冰、雷)", names.jobs)


class BoardsTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(":memory:")
        self.addCleanup(self.store.close)
        self.store.add([
            # 阿明：兩段，後來轉職升等；第二段效率比較高
            record(1, startAt=NOW - 50 * HOUR, endAt=NOW - 49 * HOUR, job="槍騎兵", level=68, cumNet=100_000),
            record(2, job="龍騎士", level=70, cumNet=360_000, mapName="死亡森林"),
            # 小華：總經驗最多；另一段只打了 5 分鐘，不滿 10 分鐘的不收，哪個榜都不會算到
            record(3, character="小華", job="祭司", level=65, cumNet=900_000, activeSec=7200,
                   startAt=NOW - 2 * HOUR, mapName="天空之塔"),
            record(4, character="小華", job="", level=None, cumNet=200_000, activeSec=300,
                   startAt=NOW - 400 * HOUR, endAt=NOW - 399 * HOUR),
        ], "::1", NOW)

    def test_exp_board_sums_per_character(self):
        board = self.store.boards(now_ms=NOW)["exp"]
        self.assertEqual([(r["character"], r["exp"], r["records"]) for r in board],
                         [("小華", 900_000, 1), ("阿明", 460_000, 2)])
        # 職業取最近一筆有讀到的，等級取最高的
        self.assertEqual([(r["job"], r["level"]) for r in board], [("祭司", 65), ("龍騎士", 70)])
        self.assertEqual(board[0]["activeSec"], 7200)

    def test_rate_board_takes_best_long_enough_record(self):
        board = self.store.boards(now_ms=NOW)["rate"]
        self.assertEqual([(r["character"], r["rate"]) for r in board], [("小華", 450_000), ("阿明", 360_000)])
        # 等級、地圖是創下紀錄的那一段的
        self.assertEqual((board[1]["level"], board[1]["mapName"], board[1]["job"]), (70, "死亡森林", "龍騎士"))

    def test_rate_board_carries_the_coupon_time_of_that_record(self):
        self.store.add([record(9, character="阿強", cumNet=2_000_000, boost15Sec=0, boost2Sec=3000)], "::1", NOW)
        board = self.store.boards(now_ms=NOW)["rate"]
        self.assertEqual((board[0]["character"], board[0]["boost15Sec"], board[0]["boost2Sec"]), ("阿強", 0, 3000))
        self.assertIsNone(board[-1]["boost2Sec"])       # 沒記加倍時間的舊紀錄

    def test_boards_carry_the_prayer_time(self):
        self.store.add([record(9, character="阿強", cumNet=2_000_000, prayerSec=2400)], "::1", NOW)
        board = self.store.boards(now_ms=NOW)["rate"]
        self.assertEqual((board[0]["character"], board[0]["prayerSec"]), ("阿強", 2400))
        self.assertIsNone(board[-1]["prayerSec"])
        rows = self.store.training(now_ms=NOW)["rows"]
        self.assertIn(2400, [r["prayerSec"] for r in rows])

    def test_level_board(self):
        board = self.store.boards(now_ms=NOW)["level"]
        self.assertEqual([(r["character"], r["level"], r["job"]) for r in board],
                         [("阿明", 70, "龍騎士"), ("小華", 65, "祭司")])

    def test_days_window_and_limit(self):
        recent = self.store.boards(days=1, now_ms=NOW)
        self.assertEqual([(r["character"], r["exp"]) for r in recent["exp"]], [("小華", 900_000), ("阿明", 360_000)])
        self.assertEqual(len(self.store.boards(limit=1, now_ms=NOW)["exp"]), 1)

    def test_period_is_calendar_week_or_month_in_taiwan_time(self):
        import datetime as dt
        tw = dt.timezone(dt.timedelta(hours=8))
        ms = lambda *a: int(dt.datetime(*a, tzinfo=tw).timestamp() * 1000)
        # 2026-12-02 是星期三：這週從 11/30（一）00:00 起，這個月從 12/1 00:00 起
        now = ms(2026, 12, 2, 15, 0)
        self.assertEqual(app.window_start(now, "week"), ms(2026, 11, 30))
        self.assertEqual(app.window_start(now, "month"), ms(2026, 12, 1))
        # 星期日深夜還是同一週；台灣時間週一 00:00（UTC 還是星期日）就換新的一週
        self.assertEqual(app.window_start(ms(2026, 12, 6, 23, 59), "week"), ms(2026, 11, 30))
        self.assertEqual(app.window_start(ms(2026, 12, 7, 0, 0), "week"), ms(2026, 12, 7))
        self.assertEqual(app.window_start(ms(2026, 12, 7, 0, 30), "week"), ms(2026, 12, 7))
        # 月底最後一刻、跨年的 1 號
        self.assertEqual(app.window_start(ms(2026, 12, 31, 23, 59), "month"), ms(2026, 12, 1))
        self.assertEqual(app.window_start(ms(2027, 1, 1, 0, 0), "month"), ms(2027, 1, 1))
        self.assertEqual(app.window_start(ms(2027, 1, 1, 0, 0), "week"), ms(2026, 12, 28))
        # 沒給 period：舊的 days、全部
        self.assertEqual(app.window_start(now, None, 7), now - 7 * app.DAY_MS)
        self.assertEqual(app.window_start(now), 0)

    def test_period_filters_boards(self):
        week = app.window_start(NOW, "week")
        out = self.store.boards(now_ms=NOW, period="week")
        self.assertEqual((out["period"], out["since"]), ("week", week))
        expected = sorted({r["character"] for r in self.store.boards(now_ms=NOW)["exp"]})
        self.assertTrue(all(r["character"] in expected for r in out["exp"]))
        # 這週一 00:00 前一刻結束的那段不算，剛好在那一刻結束的算
        self.store.add([record(10, character="週日", startAt=week - HOUR - 1, endAt=week - 1),
                        record(11, character="週一", startAt=week - HOUR, endAt=week)], "::1", NOW)
        names = [r["character"] for r in self.store.boards(now_ms=NOW, period="week")["exp"]]
        self.assertIn("週一", names)
        self.assertNotIn("週日", names)
        rows = self.store.training(now_ms=NOW, period="month")
        self.assertEqual(rows["since"], app.window_start(NOW, "month"))

    def test_board_never_leaks_uid_or_ip(self):
        text = json.dumps(self.store.boards(now_ms=NOW))
        self.assertNotIn(uid(1), text)
        self.assertNotIn("::1", text)

    def test_cached_board_refreshes_after_write(self):
        self.assertEqual(len(self.store.boards()["exp"]), 2)
        self.store.add([record(9, character="新人")], "::1", NOW)
        self.assertEqual(len(self.store.boards()["exp"]), 3)


class TrainingTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(":memory:")
        self.addCleanup(self.store.close)
        self.store.add([
            # 死亡森林、龍騎士、61–70：兩個人各一小時，合起來算
            record(1, cumNet=360_000),
            record(2, character="小美", level=65, cumNet=180_000),
            # 同一張圖同一個職業，升到 71 就是另一個區間
            record(3, level=71, cumNet=400_000),
            # 天空之塔、祭司、61–70：最近一段效率高，很久以前那段拉低了全期的平均
            record(4, character="小華", job="祭司", level=65, mapName="天空之塔", cumNet=900_000, activeSec=7200,
                   startAt=NOW - 2 * HOUR),
            record(5, character="小華", job="祭司", level=62, mapName="天空之塔", cumNet=100_000,
                   startAt=NOW - 400 * HOUR, endAt=NOW - 399 * HOUR),
            # 活躍不到 10 分鐘的根本不收；沒讀到地圖、職業、等級的不算
            record(6, character="路人", job="法師", level=30, mapName="姑姑鐘", cumNet=9_000_000, activeSec=300),
            record(7, mapName=""), record(8, job=""), record(9, level=None),
            record(10, character="路人", job="法師", level=30, mapName="姑姑鐘", cumNet=30_000, activeSec=600),
        ], "::1", NOW)

    def rows(self, **kw):
        return [(r["mapName"], r["job"], r["levelFrom"], r["levelTo"], r["rate"])
                for r in self.store.training(now_ms=NOW, **kw)["rows"]]

    def test_groups_by_map_job_and_level_band(self):
        out = self.store.training(now_ms=NOW)
        self.assertEqual(self.rows(), [
            ("死亡森林", "龍騎士", 71, 80, 400_000),
            ("天空之塔", "祭司", 61, 70, 333_333),
            ("死亡森林", "龍騎士", 61, 70, 270_000),
            ("姑姑鐘", "法師", 21, 30, 180_000),
        ])
        low = out["rows"][2]
        self.assertEqual((low["exp"], low["activeSec"], low["records"], low["characters"]), (540_000, 7200, 2, 2))
        # 篩選用的選項：這段期間有資料的職業與區間起點
        self.assertEqual((out["jobs"], out["levels"]), (["法師", "祭司", "龍騎士"], [21, 61, 71]))

    def test_filters_and_window(self):
        self.assertEqual([r[4] for r in self.rows(job="龍騎士")], [400_000, 270_000])
        self.assertEqual([r[:2] for r in self.rows(level=65)], [("天空之塔", "祭司"), ("死亡森林", "龍騎士")])
        self.assertEqual(self.rows(job="祭司", level=70, days=1), [("天空之塔", "祭司", 61, 70, 450_000)])
        self.assertEqual(self.rows(job="沒這個職業"), [])
        self.assertEqual(len(self.rows(limit=1)), 1)

    def test_never_leaks_uid_ip_or_names(self):
        text = json.dumps(self.store.training(now_ms=NOW), ensure_ascii=False)
        for secret in (uid(1), "::1", "阿明", "小華"):
            self.assertNotIn(secret, text)

    def test_cached_until_a_write(self):
        self.assertEqual(len(self.store.training()["rows"]), 4)
        self.store.add([record(20, mapName="新地圖")], "::1", NOW)
        self.assertEqual(len(self.store.training()["rows"]), 5)


def key(n: int) -> str:
    """第 n 個瀏覽器的金鑰。"""
    return f"11111111-1111-4111-8111-{n:012x}"


LOOK = {"skin": 1, "hair": 30027, "face": 20100, "mix": {"hair": 3, "face": None},
        "worn": {"cap": 1002140, "weapon": 1702000}, "group": 30}


class LooksTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(":memory:")
        self.addCleanup(self.store.close)
        self.a, self.b = app.owner_of(key(1)), app.owner_of(key(2))

    def owners(self):
        return dict(self.store._db.execute("SELECT uid, owner FROM records").fetchall())

    def test_look_is_checked_and_trimmed_to_known_fields(self):
        self.assertEqual(app.validate_look({**LOOK, "extra": "x", "pic": "data:image/png;base64,AAAA"}), LOOK)
        # 沒寫的混色、部位、武器類型就是沒有
        self.assertEqual(app.validate_look({"skin": 0, "hair": 30000, "face": 20000}),
                         {"skin": 0, "hair": 30000, "face": 20000, "mix": {"hair": None, "face": None}, "worn": {}, "group": None})
        bad = [
            None, [], "x", {}, {**LOOK, "skin": -1}, {**LOOK, "skin": "1"}, {**LOOK, "skin": True}, {**LOOK, "hair": None},
            {**LOOK, "face": 1.5}, {**LOOK, "hair": 10 ** 8}, {**LOOK, "mix": []}, {**LOOK, "mix": {"hair": "3"}},
            {**LOOK, "worn": []}, {**LOOK, "worn": {"cap": "1002140"}}, {**LOOK, "worn": {"cap": None}},
            {**LOOK, "worn": {"<b>": 1}}, {**LOOK, "worn": {"": 1}}, {**LOOK, "worn": {"x" * 25: 1}},
            {**LOOK, "worn": {f"part{chr(97 + n)}": 1 for n in range(app.LOOK_PARTS + 1)}}, {**LOOK, "group": "30"},
        ]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(app.Invalid):
                app.validate_look(raw)

    def test_key_is_stored_hashed(self):
        self.assertRegex(self.a, r"^[0-9a-f]{64}$")
        self.assertNotEqual(self.a, self.b)
        self.assertNotIn(key(1), self.a)
        for raw in (None, "", "abc", 5, key(10).upper(), key(1) + "x"):      # key(10) 的尾巴是 a，大寫就不合格
            self.assertIsNone(app.owner_of(raw))

    def test_first_uploader_owns_a_record_and_old_records_are_claimed_on_resend(self):
        self.store.add([record(1)], "::1", NOW)                    # 這個功能上線前收的：沒有主
        self.store.add([record(2)], "::1", NOW, owner=self.a)
        self.assertEqual(self.owners(), {uid(1): None, uid(2): self.a})
        # 網頁每次開頁都重傳：沒主的歸重傳的人，已經有主的不改
        self.store.add([record(1), record(2)], "::1", NOW, owner=self.b)
        self.assertEqual(self.owners(), {uid(1): self.b, uid(2): self.a})
        self.assertEqual(self.store.count(), 2)

    def test_only_a_browser_with_records_of_the_character_can_set_its_look(self):
        self.store.add([record(1)], "::1", NOW, owner=self.a)
        self.assertFalse(self.store.set_look(self.b, "阿明", LOOK, "::1", NOW))
        self.assertFalse(self.store.set_look(self.a, "別人", LOOK, "::1", NOW))
        self.assertEqual(self.store.my_looks(self.a), [{"character": "阿明", "look": None}])
        self.assertTrue(self.store.set_look(self.a, "阿明", LOOK, "203.0.113.9", NOW))
        self.assertEqual(self.store.my_looks(self.a), [{"character": "阿明", "look": LOOK}])
        self.assertEqual(self.store.my_looks(self.b), [])
        self.assertEqual(self.store._db.execute("SELECT owner, ip, updated_at FROM looks").fetchall(),
                         [(self.a, "203.0.113.9", NOW)])

    def test_two_browsers_with_the_same_character_can_both_change_it(self):
        self.store.add([record(1)], "::1", NOW, owner=self.a)
        self.store.add([record(2)], "::1", NOW, owner=self.b)
        self.store.set_look(self.a, "阿明", LOOK, "::1", NOW)
        other = {**LOOK, "hair": 30030, "worn": {}}
        self.assertTrue(self.store.set_look(self.b, "阿明", other, "::1", NOW + 1))
        # 後設的蓋掉先設的，兩邊看到的都是現在這一套
        self.assertEqual(self.store.my_looks(self.a), [{"character": "阿明", "look": other}])
        self.assertTrue(self.store.set_look(self.a, "阿明", None, "::1", NOW + 2))
        self.assertEqual(self.store.my_looks(self.b), [{"character": "阿明", "look": None}])
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM looks").fetchone()[0], 0)

    def test_board_carries_the_looks_of_the_characters_listed(self):
        names = ["甲", "乙", "丙", "丁"]
        self.store.add([record(n + 1, character=name, cumNet=1_000_000 - n * 1000, level=90 - n)
                        for n, name in enumerate(names)], "::1", NOW, owner=self.a)
        self.assertEqual(self.store.boards(now_ms=NOW)["looks"], {})
        for name in ("乙", "丁"):
            self.store.set_look(self.a, name, {**LOOK, "skin": names.index(name)}, "::1", NOW)
        # 榜上的人有設的都附上（頒獎台畫全身、名單畫頭像）；設完造型快取也要跟著更新
        self.assertEqual(self.store.boards()["looks"], {"乙": {**LOOK, "skin": 1}, "丁": {**LOOK, "skin": 3}})
        # 沒擠進這次回應的人（limit 之外）不送
        self.assertEqual(self.store.boards(limit=3, now_ms=NOW)["looks"], {"乙": {**LOOK, "skin": 1}})
        text = json.dumps(self.store.boards(now_ms=NOW))
        self.assertNotIn(self.a, text)
        self.assertNotIn(key(1), text)

    def test_runway_lists_every_character_with_a_look(self):
        self.store.add([record(1, character="乙", job="法師", level=30, endAt=NOW - HOUR, startAt=NOW - 2 * HOUR),
                        record(2, character="乙", job="祭司", level=35),
                        record(3, character="甲", level=80),
                        record(4, character="丙", level=50)], "::1", NOW, owner=self.a)
        self.assertEqual(self.store.runway(), {"characters": []})
        for name in ("乙", "甲"):
            self.store.set_look(self.a, name, LOOK, "::1", NOW)
        # 沒設造型的（丙）不列；職業是最近一筆的、等級是最高的；設完造型快取跟著更新
        self.assertEqual(self.store.runway()["characters"], sorted([
            {"character": "乙", "job": "祭司", "level": 35, "look": LOOK},
            {"character": "甲", "job": "龍騎士", "level": 80, "look": LOOK},
        ], key=lambda c: c["character"]))
        self.assertNotIn(self.a, json.dumps(self.store.runway()))

    def test_runway_skips_looks_left_on_a_name_without_counted_records(self):
        # 實例：o婗婗o 讀成 o盡刀o 時替 o盡刀o 設了造型，紀錄改回 o婗婗o 後（它自己也有造型）造型留在沒有紀錄的名字上
        self.store.add([record(1, character="正名", level=60), record(2, character="讀錯", level=60),
                        record(3, character="不算", job="沒這職業")], "::1", NOW, owner=self.a)
        for name in ("正名", "讀錯", "不算"):
            self.store.set_look(self.a, name, LOOK, "::1", NOW)
        # 改名現在會把空殼刪掉（見 test_rename_drops_looks_it_cannot_move），這裡直接模擬 v0.57.2 以前留下的
        self.store._db.execute("UPDATE records SET character = '正名' WHERE character = '讀錯'")
        # 只有不算排行榜的紀錄的（不算）也不列
        self.assertEqual([c["character"] for c in self.store.runway()["characters"]], ["正名"])

    def test_rename_drops_looks_it_cannot_move(self):
        self.store.add([record(1, character="正名"), record(2, character="讀錯一"), record(3, character="讀錯二"),
                        record(4, character="別人也有")], "::1", NOW, owner=self.a)
        self.store.add([record(5, character="別人也有")], "::1", NOW, owner=self.b)
        for name in ("正名", "讀錯一", "讀錯二", "別人也有"):
            self.store.set_look(self.a, name, {**LOOK, "skin": len(name)}, "::1", NOW)
        self.assertEqual(self.store.rename(self.a, ["讀錯一", "讀錯二", "別人也有"], "正名"), 3)
        looks = dict(self.store._db.execute("SELECT character, look FROM looks").fetchall())
        # 新名字原本的造型不動；搬不過去的舊造型刪掉；舊名字還有別人的紀錄（角色還在）就留著
        self.assertEqual(set(looks), {"正名", "別人也有"})
        self.assertEqual(json.loads(looks["正名"])["skin"], 2)

    def test_rename_moves_the_look_when_the_new_name_has_none(self):
        self.store.add([record(1, character="讀錯一"), record(2, character="讀錯二")], "::1", NOW, owner=self.a)
        for name in ("讀錯一", "讀錯二"):
            self.store.set_look(self.a, name, LOOK, "::1", NOW)
        self.store.rename(self.a, ["讀錯一", "讀錯二"], "正名")
        # 兩個舊名字都有造型：搬一個過去，另一個刪掉
        self.assertEqual([c for (c,) in self.store._db.execute("SELECT character FROM looks")], ["正名"])

    def test_database_from_before_gets_the_new_column(self):
        import sqlite3
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "old.db"
        old = sqlite3.connect(path)
        # v0.34 的資料表：沒有 owner 欄、沒有 looks 表
        old.executescript(app.SCHEMA.split("CREATE TABLE IF NOT EXISTS looks")[0].replace(",\n    owner       TEXT,", "").split("    status ")[0].rstrip() + "\n) WITHOUT ROWID;")
        old.execute("INSERT INTO records VALUES (?, '阿明', '龍騎士', 70, 'm', '死亡森林', ?, ?, 360000, 3600, 0, '::1', ?)",
                    (uid(1), NOW - HOUR, NOW, NOW))
        old.commit()
        old.close()
        store = make_store(path)
        self.addCleanup(store.close)
        self.assertEqual(store._db.execute("SELECT uid, owner FROM records").fetchall(), [(uid(1), None)])
        store.add([record(1)], "::1", NOW, owner=self.a)
        self.assertTrue(store.set_look(self.a, "阿明", LOOK, "::1", NOW))


def glyph(**over) -> dict:
    """網頁回報的一個字形：楓幣 1,234 學到的「3」（5x9）。"""
    base = {"kind": "meso", "char": "3", "h": 9, "w": 5, "bits": "dGMYxcBj", "value": "1234",
            "frame": [1366, 768], "source": [2560, 1599], "version": "0.42.1"}
    base.update(over)
    return base


class GlyphsTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(":memory:")
        self.addCleanup(self.store.close)

    def rows(self):
        return self.store._db.execute(
            "SELECT kind, char, reporter, value, frame_w, source_w, version FROM glyphs ORDER BY reporter").fetchall()

    def test_good_glyph_maps_to_columns(self):
        row = app.validate_glyph(glyph())
        self.assertEqual((row["kind"], row["char"], row["h"], row["w"]), ("meso", "3", 9, 5))
        self.assertEqual((row["frame_w"], row["frame_h"], row["source_w"], row["source_h"]), (1366, 768, 2560, 1599))

    def test_rejects_bad_glyphs(self):
        bad = [
            {"kind": "exp"}, {"char": "33"}, {"char": "a"}, {"char": "٣"}, {"h": 0}, {"w": 41}, {"h": 9.5},
            {"bits": "dGMYxcBjGAA="}, {"bits": "!!!"}, {"bits": None}, {"value": "12,34"}, {"value": "1245"},
            {"frame": [1366]}, {"source": [0, 10]}, {"frame": [True, 768]}, {"version": "x" * 21},
        ]
        for over in bad:
            with self.subTest(over=over):
                self.assertRaises(app.Invalid, app.validate_glyph, glyph(**over))

    def test_same_browser_reports_a_glyph_once(self):
        owner = app.owner_of(uid(9))
        self.assertEqual(self.store.add_glyphs([glyph(), glyph(), {"kind": "x"}], "203.0.113.9", NOW, owner=owner), (2, 1))
        self.store.add_glyphs([glyph(value="3")], "203.0.113.9", NOW, owner=owner)
        self.store.add_glyphs([glyph()], "198.51.100.7", NOW)        # 另一台、沒帶金鑰的
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][2], owner)
        self.assertEqual(rows[1][2], "ip:198.51.100.7")


class LimiterAndIpTest(unittest.TestCase):
    def test_rate_limit_per_ip_and_window(self):
        limiter = app.RateLimiter(limit=2, window=60)
        self.assertEqual([limiter.allow("a", 0), limiter.allow("a", 1), limiter.allow("a", 2)], [True, True, False])
        self.assertTrue(limiter.allow("b", 2))
        self.assertTrue(limiter.allow("a", 61))

    def test_forwarded_header_only_trusted_from_loopback(self):
        headers = {"CF-Connecting-IP": "203.0.113.7", "X-Forwarded-For": "198.51.100.2, 10.0.0.1"}
        self.assertEqual(app.client_ip("127.0.0.1", headers), "203.0.113.7")
        self.assertEqual(app.client_ip("::1", {"X-Forwarded-For": "198.51.100.2, 10.0.0.1"}), "198.51.100.2")
        self.assertEqual(app.client_ip("192.168.1.5", headers), "192.168.1.5")
        self.assertEqual(app.client_ip("127.0.0.1", {"CF-Connecting-IP": "not-an-ip"}), "127.0.0.1")
        self.assertEqual(app.client_ip("127.0.0.1", {}), "127.0.0.1")


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store(":memory:")
        self.server = app.make_server("127.0.0.1", 0, self.store, app.RateLimiter(limit=1000))
        # 出錯的請求會寫 log，測試裡故意送一堆壞請求，別洗版
        self.server.RequestHandlerClass.log_message = lambda *args: None
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

        def stop():
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)
            self.store.close()
        self.addCleanup(stop)

    def call(self, method: str, path: str, body=None, headers=None):
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                raw = res.read()
                return res.status, dict(res.headers), raw
        except urllib.error.HTTPError as err:
            with err:
                return err.code, dict(err.headers), err.read()

    def test_upload_then_board(self):
        now = app.time.time() * 1000
        rec = record(1, startAt=now - HOUR, endAt=now)
        status, headers, raw = self.call("POST", "/api/records", {"records": [rec, record(2, cumNet=0)]},
                                         {"Content-Type": "application/json", "X-Forwarded-For": "203.0.113.50"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        out = json.loads(raw)
        self.assertEqual(out["accepted"], [uid(1)])
        self.assertEqual(out["rejected"][0]["uid"], uid(2))
        self.assertEqual(out["uncounted"], [])
        # 測試是從本機連的，所以轉送標頭裡的位址算數
        self.assertEqual(self.store._db.execute("SELECT ip FROM records").fetchall(), [("203.0.113.50",)])

        status, _, raw = self.call("GET", "/api/leaderboard?days=7&limit=5")
        self.assertEqual(status, 200)
        board = json.loads(raw)
        self.assertEqual(board["exp"][0]["character"], "阿明")
        self.assertNotIn(uid(1), raw.decode("utf-8"))
        self.assertNotIn("203.0.113.50", raw.decode("utf-8"))

        self.assertEqual(json.loads(self.call("GET", "/api/health")[2]), {"ok": True, "records": 1, "counted": 1})

    def test_old_pages_cannot_delete_any_more(self):
        # 收下的紀錄不刪。舊版網頁還會來叫刪除，照樣回 204（不然它會卡著一直重試、後面的也傳不上來），但什麼都不動
        now = app.time.time() * 1000
        self.call("POST", "/api/records", {"records": [record(1, startAt=now - HOUR, endAt=now)]},
                  {"Content-Type": "application/json"})
        self.assertEqual(self.call("DELETE", f"/api/records/{uid(1)}")[0], 204)
        status, _headers, raw = self.call("POST", "/api/records/delete", {"uids": [uid(1), "not-a-uid"]},
                                          {"Content-Type": "application/json"})
        self.assertEqual((status, raw), (204, b""))
        self.assertEqual(self.store.count(), 1)

    def test_resend_is_ignored(self):
        # 網頁每次開啟都整批重傳：同樣的 uid 再來幾次都只有一筆，回應照樣說收下了
        now = app.time.time() * 1000
        batch = {"records": [record(n, startAt=now - HOUR, endAt=now) for n in (1, 2, 3)]}
        for _ in range(3):
            status, _headers, raw = self.call("POST", "/api/records", batch, {"Content-Type": "application/json"})
            self.assertEqual((status, json.loads(raw)["accepted"]), (200, [uid(1), uid(2), uid(3)]))
        self.assertEqual(self.store.count(), 3)

    def test_glyphs_over_http(self):
        post = lambda body: self.call("POST", "/api/glyphs", body, {"Content-Type": "application/json"})   # noqa: E731
        status, _headers, raw = post({"key": uid(9), "glyphs": [glyph(), glyph(char="9")]})
        self.assertEqual((status, json.loads(raw)), (200, {"accepted": 1, "rejected": 1}))
        self.assertEqual(post({"glyphs": [glyph()]})[0], 200)                  # 不帶金鑰也收
        self.assertEqual(post({"key": "bad", "glyphs": [glyph()]})[0], 400)
        self.assertEqual(post({"glyphs": []})[0], 400)
        self.assertEqual(post({"glyphs": [glyph()] * (app.MAX_GLYPHS + 1)})[0], 400)
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM glyphs").fetchone()[0], 2)

    def test_rename_over_http(self):
        """辨識讀錯名字，使用者修正：只改自己名下的紀錄，造型跟著搬，排行榜馬上看得到。"""
        now = app.time.time() * 1000
        post = lambda path, body: self.call("POST", path, body, {"Content-Type": "application/json"})   # noqa: E731
        mine = [record(1, character="o媚如o", startAt=now - HOUR, endAt=now),
                record(2, character=",卍米糕玄師寢", startAt=now - HOUR, endAt=now),
                record(3, character="阿明", startAt=now - HOUR, endAt=now)]
        self.assertEqual(post("/api/records", {"key": key(1), "records": mine})[0], 200)
        theirs = [record(4, character="o媚如o", startAt=now - HOUR, endAt=now)]
        self.assertEqual(post("/api/records", {"key": key(2), "records": theirs})[0], 200)
        self.assertEqual(post("/api/looks", {"key": key(1), "character": "o媚如o", "look": LOOK})[0], 200)

        status, _headers, raw = post("/api/records/rename", {"key": key(1), "from": ["o媚如o", "o媚媚o"], "to": " o婗婗o "})
        self.assertEqual((status, json.loads(raw)), (200, {"renamed": 1}))
        rows = dict(self.store._db.execute("SELECT uid, character FROM records").fetchall())
        self.assertEqual(rows, {uid(1): "o婗婗o", uid(2): ",卍米糕玄師寢", uid(3): "阿明", uid(4): "o媚如o"})
        board = json.loads(self.call("GET", "/api/leaderboard")[2])
        self.assertIn("o婗婗o", [r["character"] for r in board["exp"]])
        self.assertEqual(board["looks"], {"o婗婗o": LOOK})
        # 沒有這個名字的紀錄：改了 0 筆，不算錯
        self.assertEqual(json.loads(post("/api/records/rename", {"key": key(1), "from": ["不存在"], "to": "x"})[2]), {"renamed": 0})
        # 改回自己已經在用的名字可以（新名字只有自己的紀錄）
        self.assertEqual(json.loads(post("/api/records/rename", {"key": key(1), "from": ["阿明"], "to": "o婗婗o"})[2]), {"renamed": 1})

    def test_rename_cannot_take_another_browsers_character(self):
        """改成別人的名字：整個拒絕，不能拿到那個角色的造型權限，也不能灌進人家的排行榜。"""
        now = app.time.time() * 1000
        post = lambda path, body: self.call("POST", path, body, {"Content-Type": "application/json"})   # noqa: E731
        self.assertEqual(post("/api/records", {"key": key(1), "records": [
            record(1, character="小明", startAt=now - HOUR, endAt=now)]})[0], 200)
        self.assertEqual(post("/api/looks", {"key": key(1), "character": "小明", "look": LOOK})[0], 200)
        self.assertEqual(post("/api/records", {"key": key(2), "records": [
            record(2, character="壞人", startAt=now - HOUR, endAt=now)]})[0], 200)

        status, _headers, raw = post("/api/records/rename", {"key": key(2), "from": ["壞人"], "to": "小明"})
        self.assertEqual(status, 409)
        self.assertIn("小明", json.loads(raw)["error"])
        rows = dict(self.store._db.execute("SELECT uid, character FROM records").fetchall())
        self.assertEqual(rows, {uid(1): "小明", uid(2): "壞人"})
        self.assertEqual(post("/api/looks", {"key": key(2), "character": "小明", "look": None})[0], 403)
        self.assertEqual(json.loads(self.call("GET", "/api/leaderboard")[2])["looks"], {"小明": LOOK})

        # 沒記主的舊紀錄也當作別人的
        self.store._db.execute("UPDATE records SET owner = NULL WHERE uid = ?", (uid(1),))
        self.assertEqual(post("/api/records/rename", {"key": key(2), "from": ["壞人"], "to": "小明"})[0], 409)

        bad = [
            {"from": ["o媚如o"], "to": "x"}, {"key": "nope", "from": ["a"], "to": "b"},
            {"key": key(1), "from": [], "to": "b"}, {"key": key(1), "from": "a", "to": "b"},
            {"key": key(1), "from": ["a"] * (app.RENAME_MAX + 1), "to": "b"}, {"key": key(1), "from": ["a"], "to": ""},
            {"key": key(1), "from": ["a"], "to": "x" * 25}, {"key": key(1), "from": [5], "to": "b"},
            {"key": key(1), "from": ["b"], "to": "b"},
        ]
        for body in bad:
            self.assertEqual(post("/api/records/rename", body)[0], 400, body)

    def test_key_merge_moves_records_and_looks(self):
        """貼上別台電腦的裝置代碼：舊金鑰的紀錄與造型歸到新金鑰，之後改名成那台的角色就不會被擋。"""
        now = app.time.time() * 1000
        post = lambda path, body: self.call("POST", path, body, {"Content-Type": "application/json"})   # noqa: E731
        self.assertEqual(post("/api/records", {"key": key(1), "records": [
            record(1, character="小明", startAt=now - HOUR, endAt=now)]})[0], 200)
        self.assertEqual(post("/api/records", {"key": key(2), "records": [
            record(2, character="小朋", startAt=now - HOUR, endAt=now)]})[0], 200)
        self.assertEqual(post("/api/looks", {"key": key(2), "character": "小朋", "look": LOOK})[0], 200)
        self.assertEqual(post("/api/records/rename", {"key": key(2), "from": ["小朋"], "to": "小明"})[0], 409)

        status, _headers, raw = post("/api/key/merge", {"key": key(2), "into": key(1)})
        self.assertEqual((status, json.loads(raw)), (200, {"moved": 1}))
        self.assertEqual(self.store._db.execute("SELECT owner FROM looks").fetchone()[0], app.owner_of(key(1)))
        self.assertEqual(json.loads(post("/api/looks/mine", {"key": key(2)})[2]), {"characters": []})
        status, _headers, raw = post("/api/records/rename", {"key": key(1), "from": ["小朋"], "to": "小明"})
        self.assertEqual((status, json.loads(raw)), (200, {"renamed": 1}))
        # 舊金鑰已經沒東西：再搬一次是 0 筆
        self.assertEqual(json.loads(post("/api/key/merge", {"key": key(2), "into": key(1)})[2]), {"moved": 0})

        for body in ({"key": key(1)}, {"key": key(1), "into": key(1)}, {"key": key(1), "into": "nope"},
                     {"into": key(1)}):
            self.assertEqual(post("/api/key/merge", body)[0], 400, body)

    def test_looks_over_http(self):
        now = app.time.time() * 1000
        post = lambda path, body: self.call("POST", path, body, {"Content-Type": "application/json"})   # noqa: E731
        recs = [record(1, startAt=now - HOUR, endAt=now)]
        self.assertEqual(post("/api/records", {"key": key(1), "records": recs})[0], 200)
        # 別的瀏覽器重傳同一筆、或沒傳過這個角色：都不能設
        self.assertEqual(post("/api/records", {"key": key(2), "records": recs})[0], 200)
        status, _headers, raw = post("/api/looks", {"key": key(2), "character": "阿明", "look": LOOK})
        self.assertEqual((status, "沒有上傳過" in raw.decode("utf-8")), (403, True))
        self.assertEqual(json.loads(post("/api/looks/mine", {"key": key(2)})[2]), {"characters": []})

        self.assertEqual(json.loads(post("/api/looks", {"key": key(1), "character": " 阿明 ", "look": {**LOOK, "junk": 1}})[2]), {"ok": True})
        self.assertEqual(json.loads(post("/api/looks/mine", {"key": key(1)})[2]), {"characters": [{"character": "阿明", "look": LOOK}]})
        raw = self.call("GET", "/api/leaderboard")[2].decode("utf-8")
        self.assertEqual(json.loads(raw)["looks"], {"阿明": LOOK})
        for secret in (key(1), app.owner_of(key(1)), uid(1)):
            self.assertNotIn(secret, raw)

        self.assertEqual(post("/api/looks", {"key": key(1), "character": "阿明", "look": None})[0], 200)
        self.assertEqual(json.loads(self.call("GET", "/api/leaderboard")[2])["looks"], {})

        bad = [
            ("/api/looks", {"character": "阿明", "look": LOOK}), ("/api/looks", {"key": "nope", "character": "阿明", "look": LOOK}),
            ("/api/looks", {"key": key(1), "look": LOOK}), ("/api/looks", {"key": key(1), "character": "x" * 25, "look": LOOK}),
            ("/api/looks", {"key": key(1), "character": "阿明", "look": {"skin": "x"}}), ("/api/looks", [1]),
            ("/api/looks/mine", {}), ("/api/looks/mine", {"key": 5}), ("/api/records", {"key": "nope", "records": recs}),
        ]
        for path, body in bad:
            self.assertEqual(post(path, body)[0], 400, (path, body))
        # 舊版網頁上傳不帶金鑰，照收
        self.assertEqual(post("/api/records", {"records": [record(3, startAt=now - HOUR, endAt=now)]})[0], 200)

    def test_preflight(self):
        status, headers, _ = self.call("OPTIONS", "/api/records", headers={
            "Origin": "https://andy971029.github.io", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type"})
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertIn("DELETE", headers["Access-Control-Allow-Methods"])
        self.assertIn("Content-Type", headers["Access-Control-Allow-Headers"])

    def test_bad_requests(self):
        self.assertEqual(self.call("POST", "/api/records", b"{not json")[0], 400)
        self.assertEqual(self.call("POST", "/api/records", {"records": []})[0], 400)
        self.assertEqual(self.call("POST", "/api/records", {"records": [record(1)] * (app.MAX_BATCH + 1)})[0], 400)
        self.assertEqual(self.call("POST", "/api/records", ["x"])[0], 400)
        # 太大的內容後端不讀、回 413 就斷線；用戶端有時還在送就被斷，連回應都收不到，兩種都算擋下來了
        try:
            self.assertEqual(self.call("POST", "/api/records", b"x" * (app.MAX_BODY + 1))[0], 413)
        except OSError:
            pass
        self.assertEqual(self.store.count(), 0)
        self.assertEqual(self.call("POST", "/api/nope", {"records": [record(1)]})[0], 404)
        self.assertEqual(self.call("GET", "/api/leaderboard?days=abc")[0], 400)
        self.assertEqual(self.call("GET", "/api/leaderboard?period=year")[0], 400)
        self.assertEqual(self.call("GET", "/api/training?period=day")[0], 400)
        status, _, raw = self.call("GET", "/api/leaderboard?period=week")
        self.assertEqual((status, json.loads(raw)["period"]), (200, "week"))
        self.assertEqual(self.call("GET", "/api/leaderboard?limit=100000")[0], 400)
        self.assertEqual(self.call("GET", "/nope")[0], 404)
        self.assertEqual(self.call("DELETE", "/api/records/not-a-uid")[0], 404)
        self.assertEqual(self.store.count(), 0)

    def test_training_over_http(self):
        now = app.time.time() * 1000
        recs = [record(1, startAt=now - HOUR, endAt=now),
                record(2, character="小華", job="祭司", level=35, mapName="天空之塔", startAt=now - HOUR, endAt=now)]
        self.call("POST", "/api/records", {"records": recs}, {"Content-Type": "application/json"})
        query = urllib.parse.urlencode({"job": "祭司", "level": 31, "days": 7, "limit": 5})
        status, _headers, raw = self.call("GET", "/api/training?" + query)
        out = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual([(r["mapName"], r["job"], r["levelFrom"], r["levelTo"]) for r in out["rows"]],
                         [("天空之塔", "祭司", 31, 40)])
        self.assertEqual((out["jobs"], out["levels"]), (["祭司", "龍騎士"], [31, 61]))
        self.assertEqual(len(json.loads(self.call("GET", "/api/training")[2])["rows"]), 2)
        for bad in ("level=0", "level=301", "level=x", "days=0", "limit=100000", "job=" + "x" * 25):
            self.assertEqual(self.call("GET", "/api/training?" + bad)[0], 400, bad)

    def test_root_redirects_to_the_site_and_rate_limit(self):
        # 畫面在網站上，後端自己沒有頁面；urllib 會自動跟著轉址跑去外面，所以這裡自己發請求
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", "/")
        res = conn.getresponse()
        self.assertEqual((res.status, res.getheader("Location")), (302, app.SITE + "#rank"))
        res.read()
        self.server.RequestHandlerClass.limiter = app.RateLimiter(limit=1)
        self.assertEqual(self.call("GET", "/api/health")[0], 200)
        self.assertEqual(self.call("GET", "/api/health")[0], 429)


if __name__ == "__main__":
    unittest.main()


PNG = "data:image/png;base64," + base64.b64encode(app.PNG_MAGIC + b"crop").decode()
JPEG = base64.b64encode(app.JPEG_MAGIC + b"frame").decode()


def snapshot(**over) -> dict:
    """網頁結算一段紀錄時傳的快照。"""
    base = {"kind": "segment", "uid": uid(1), "version": "0.45.0",
            "state": {"character": "阿明", "job": "龍騎士", "level": 70, "mapName": ""},
            "crops": {"first-exp": PNG, "first-map": PNG}}
    base.update(over)
    return base


class SnapshotsTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.store = make_store(snap_dir=self.dir / "snapshots")
        self.addCleanup(self.store.close)

    def rows(self):
        return self.store._db.execute(
            "SELECT code, kind, uid, reason, note, character, reporter, files FROM snapshots ORDER BY created_at").fetchall()

    def test_segment_snapshot_is_written_to_a_folder(self):
        code = self.store.add_snapshot(app.validate_snapshot(snapshot()), "k", "::1", NOW)
        self.assertRegex(code, r"^[A-HJ-NP-Z2-9]{6}$")
        folder = self.dir / "snapshots" / code
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["first-exp.png", "first-map.png", "state.json"])
        self.assertEqual(json.loads((folder / "state.json").read_text(encoding="utf-8"))["character"], "阿明")
        self.assertEqual(self.rows(), [(code, "segment", uid(1), "", "", "阿明", "k", "state.json,first-exp.png,first-map.png")])

    def test_jpeg_crop_up_to_128kb_is_saved_as_jpg(self):
        big = app.JPEG_MAGIC + bytes(app.SNAP_CROP_BYTES - len(app.JPEG_MAGIC))
        corner = "data:image/jpeg;base64," + base64.b64encode(big).decode()
        snap = app.validate_snapshot(snapshot(crops={"first-exp": PNG, "corner": corner}))
        code = self.store.add_snapshot(snap, "k", "::1", NOW)
        folder = self.dir / "snapshots" / code
        self.assertEqual((folder / "corner.jpg").read_bytes(), big)
        self.assertTrue((folder / "first-exp.png").exists())

    def test_report_keeps_frame_note_and_log(self):
        snap = app.validate_snapshot({"version": "0.45.0", "note": "地圖讀錯\n一直是別張", "log": "[1] a\n[2] b",
                                      "state": {"character": "阿明"}, "crops": {"exp": PNG}, "frame": JPEG}, report=True)
        code = self.store.add_snapshot(snap, "k", "::1", NOW)
        folder = self.dir / "snapshots" / code
        self.assertEqual((folder / "frame.jpg").read_bytes(), app.JPEG_MAGIC + b"frame")
        self.assertIn("一直是別張", (folder / "report.txt").read_text(encoding="utf-8"))
        self.assertEqual(self.rows()[0][1:5], ("report", None, "", "地圖讀錯\n一直是別張"))

    def test_report_keeps_user_attachments(self):
        pics = [base64.b64encode(app.JPEG_MAGIC + bytes([i])).decode() for i in range(3)]
        snap = app.validate_snapshot({"version": "0.51.0", "state": {}, "attachments": pics}, report=True)
        code = self.store.add_snapshot(snap, "k", "::1", NOW)
        folder = self.dir / "snapshots" / code
        self.assertEqual([(folder / f"attach-{i + 1}.jpg").read_bytes() for i in range(3)],
                         [app.JPEG_MAGIC + bytes([i]) for i in range(3)])
        self.assertIn("attach-3.jpg", self.rows()[0][7])
        for bad in (pics + pics[:1], [PNG], "x", [None]):
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(app.Invalid):
                app.validate_snapshot({"version": "1", "state": {}, "attachments": bad}, report=True)

    def test_rejects_bad_snapshots(self):
        bad = [
            snapshot(kind="report"), snapshot(uid="x"), snapshot(kind="anomaly"), snapshot(version=""),
            snapshot(state="x"), snapshot(state={"big": "x" * 70_000}),
            snapshot(crops={"Bad Name": PNG}), snapshot(crops={"a": "not base64!"}),
            snapshot(crops={"a": "data:image/gif;base64," + base64.b64encode(b"GIF89a").decode()}),  # 不是 PNG/JPEG
            snapshot(crops={"a": base64.b64encode(app.PNG_MAGIC + bytes(app.SNAP_CROP_BYTES)).decode()}),
            snapshot(crops={f"c{i}": PNG for i in range(17)}),
            snapshot(reason="\x00"),
        ]
        for raw in bad:
            with self.subTest(raw=str(raw)[:80]), self.assertRaises(app.Invalid):
                app.validate_snapshot(raw)
        with self.assertRaises(app.Invalid):
            app.validate_snapshot({"version": "1", "state": {}, "frame": PNG}, report=True)

    def test_anomaly_needs_a_reason_and_segment_may_have_no_uid(self):
        snap = app.validate_snapshot(snapshot(kind="anomaly", uid=None, reason="讀不到地圖名稱"))
        self.assertEqual((snap["kind"], snap["uid"], snap["reason"]), ("anomaly", None, "讀不到地圖名稱"))
        self.assertIsNone(app.validate_snapshot(snapshot(uid=None, reason="讀不到角色名字"))["uid"])

    def test_daily_limit_per_browser(self):
        snap = app.validate_snapshot(snapshot())
        with unittest.mock.patch.object(app, "SNAP_DAILY", 2):
            self.store.add_snapshot(snap, "k", "::1", NOW)
            self.store.add_snapshot(snap, "k", "::1", NOW + 1)
            with self.assertRaises(app.Busy):
                self.store.add_snapshot(snap, "k", "::1", NOW + 2)
            self.store.add_snapshot(snap, "other", "::1", NOW + 3)          # 別的瀏覽器不受影響
            self.store.add_snapshot(snap, "k", "::1", NOW + app.DAY_MS + 2)  # 隔天又可以
        report = app.validate_snapshot({"version": "1", "state": {}}, report=True)
        self.store.add_snapshot(report, "k", "::1", NOW + 4)                # 回報另外算

    def test_old_and_oversized_snapshots_are_pruned(self):
        snap = app.validate_snapshot(snapshot())
        report = app.validate_snapshot({"version": "1", "state": {}}, report=True)
        old = self.store.add_snapshot(snap, "a", "::1", NOW - app.SNAP_KEEP_MS - 1)
        kept_report = self.store.add_snapshot(report, "b", "::1", NOW - app.SNAP_KEEP_MS - 1)
        fresh = self.store.add_snapshot(snap, "c", "::1", NOW)
        codes = [r[0] for r in self.rows()]
        self.assertEqual(codes, [kept_report, fresh])       # 30 天前的自動快照刪了，回報還在
        self.assertFalse((self.dir / "snapshots" / old).exists())
        # 超過容量上限：從最舊的自動快照刪起；回報不算在容量裡，也一律不刪
        self.store.snap_max_bytes = 1
        self.store.add_snapshot(report, "d", "::1", NOW + 1)
        rows = self.rows()
        self.assertEqual([r[1] for r in rows], ["report", "report"])
        self.assertFalse((self.dir / "snapshots" / fresh).exists())
        # 很久以前的回報也不刪
        self.store.add_snapshot(report, "e", "::1", NOW - 3650 * app.DAY_MS)
        self.store.add_snapshot(snap, "f", "::1", NOW + 2)
        self.assertEqual(sum(r[1] == "report" for r in self.rows()), 3)

    def test_memory_store_without_folder_refuses(self):
        store = make_store()
        self.addCleanup(store.close)
        with self.assertRaises(app.Full):
            store.add_snapshot(app.validate_snapshot(snapshot()), "k", "::1", NOW)

    def test_discord_message(self):
        state = {"character": "阿明", "level": 70, "job": "龍騎士", "mapName": ""}
        snap = app.validate_snapshot({"version": "0.45.0", "note": "@everyone 救命", "log": "x", "state": state,
                                      "crops": {f"c{i}": PNG for i in range(12)}, "frame": JPEG,
                                      "attachments": [JPEG, JPEG]}, report=True)
        payload, files = app.discord_message("ABC234", snap, state)
        self.assertIn("#ABC234", payload["content"])
        self.assertIn("阿明｜龍騎士｜Lv. 70｜--", payload["content"])
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(len(files), 10)
        self.assertEqual([f[0] for f in files[:4]], ["frame.jpg", "attach-1.jpg", "attach-2.jpg", "report.txt"])
        body, ctype = app._multipart(payload, files)
        self.assertIn(b'name="files[9]"', body)
        self.assertTrue(ctype.startswith("multipart/form-data; boundary="))

    def test_webhook_url_must_be_discord(self):
        with unittest.mock.patch.dict(app.os.environ, {app.DISCORD_ENV: "https://evil.example/x"}):
            self.assertIsNone(app.discord_webhook())
        with unittest.mock.patch.dict(app.os.environ, {app.DISCORD_ENV: "https://discord.com/api/webhooks/1/abc"}):
            self.assertEqual(app.discord_webhook(), "https://discord.com/api/webhooks/1/abc")


class SnapshotsHttpTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = make_store(snap_dir=Path(folder.name) / "snapshots")
        self.server = app.make_server("127.0.0.1", 0, self.store, app.RateLimiter(limit=1000))
        self.server.RequestHandlerClass.log_message = lambda *args: None
        self.server.RequestHandlerClass.discord = staticmethod(lambda: "https://discord.com/api/webhooks/1/abc")
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

        def stop():
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)
            self.store.close()
        self.addCleanup(stop)

    def post(self, path, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read()

    def test_snapshot_and_report_over_http(self):
        status, raw = self.post("/api/snapshots", {"key": key(1), **snapshot()})
        self.assertEqual(status, 200)
        self.assertRegex(json.loads(raw)["code"], r"^[A-HJ-NP-Z2-9]{6}$")
        sent = threading.Event()
        calls = []

        def fake_relay(*args):
            calls.append(args)
            sent.set()
        with unittest.mock.patch.object(app, "relay_to_discord", fake_relay):
            status, raw = self.post("/api/reports", {"version": "0.45.0", "note": "壞了", "log": "", "state": {},
                                                     "frame": JPEG})
            self.assertTrue(sent.wait(5))
        out = json.loads(raw)
        self.assertEqual((status, out["relayed"]), (200, True))
        self.assertEqual((calls[0][0], calls[0][1]), ("https://discord.com/api/webhooks/1/abc", out["code"]))
        reporter = self.store._db.execute("SELECT reporter FROM snapshots WHERE kind = 'report'").fetchone()[0]
        self.assertEqual(reporter, "ip:127.0.0.1")

    def test_bad_snapshots_over_http(self):
        self.assertEqual(self.post("/api/snapshots", snapshot(kind="x"))[0], 400)
        self.assertEqual(self.post("/api/snapshots", {"key": "bad", **snapshot()})[0], 400)
        big = json.dumps(snapshot(crops={"a": "A" * (app.MAX_SNAP_BODY + 10)})).encode()
        self.assertEqual(self.post("/api/snapshots", big)[0], 413)
        with unittest.mock.patch.object(app, "SNAP_DAILY", 0):
            self.assertEqual(self.post("/api/snapshots", snapshot())[0], 429)


class AdminStoreTest(unittest.TestCase):
    def setUp(self):
        self.store = make_store()
        self.addCleanup(self.store.close)

    def test_one_account_password_stored_as_sha256(self):
        self.assertFalse(self.store.has_admin())
        self.assertFalse(self.store.check_admin("boss", "pw"))
        self.store.set_admin(" boss ", "密碼1", now_ms=NOW)
        rows = self.store._db.execute("SELECT username, password_sha256 FROM admin").fetchall()
        self.assertEqual(rows, [("boss", app.hashlib.sha256("密碼1".encode()).hexdigest())])
        self.assertTrue(self.store.check_admin("boss", "密碼1"))
        self.assertFalse(self.store.check_admin("boss", "密碼2"))
        self.assertFalse(self.store.check_admin("Boss", "密碼1"))
        # 再設一次是蓋掉，不會多一列
        self.store.set_admin("chief", "x")
        self.assertEqual(self.store._db.execute("SELECT COUNT(*) FROM admin").fetchone()[0], 1)
        self.assertFalse(self.store.check_admin("boss", "密碼1"))
        self.assertTrue(self.store.check_admin("chief", "x"))
        with self.assertRaises(ValueError):
            self.store.set_admin("", "x")
        with self.assertRaises(ValueError):
            self.store.set_admin("a", "")

    def test_records_and_people(self):
        self.store.add([record(1, character="甲"), record(2, character="乙", job="怪職業")], "1.1.1.1",
                       now_ms=NOW, owner="o1")
        self.store.add([record(3, character="甲", level=71)], "2.2.2.2", now_ms=NOW + 5)
        out = self.store.admin_records()
        self.assertEqual(out["total"], 3)
        self.assertEqual(out["rows"][0]["uid"], uid(3))          # 最新收到的在前
        self.assertEqual(self.store.admin_records(status="uncounted")["total"], 1)
        self.assertEqual(self.store.admin_records(owner="-")["total"], 1)
        self.assertEqual(self.store.admin_records(owner="o1", character="甲")["total"], 1)
        self.assertEqual(self.store.admin_records(ip="2.2.2.2")["rows"][0]["character"], "甲")
        self.assertEqual(self.store.admin_records(q="乙")["total"], 1)
        self.assertEqual(self.store.admin_records(q="%")["total"], 0)  # % 是字面上的
        self.assertEqual(len(self.store.admin_records(limit=2, offset=2)["rows"]), 1)

        chars = {g["key"]: g for g in self.store.admin_people("character")}
        self.assertEqual(chars["甲"]["records"], 2)
        self.assertEqual(chars["甲"]["level"], 71)
        self.assertEqual(chars["甲"]["owners"], ["", "o1"])
        self.assertEqual(chars["甲"]["ips"], ["1.1.1.1", "2.2.2.2"])
        self.assertEqual(chars["乙"]["counted"], 0)
        owners = {g["key"]: g for g in self.store.admin_people("owner")}
        self.assertEqual(owners["o1"]["characters"], ["乙", "甲"])
        ips = self.store.admin_people("ip")
        self.assertEqual(ips[0]["key"], "2.2.2.2")              # 最近有上傳的在前


class AdminSessionsTest(unittest.TestCase):
    def test_tokens_expire_and_close(self):
        s = app.AdminSessions(ttl=10)
        token = s.open(now=0)
        self.assertTrue(s.valid(token, now=5))
        self.assertFalse(s.valid(token, now=11))
        self.assertFalse(s.valid("nope", now=1))
        self.assertFalse(s.valid(None))
        token = s.open()
        s.close(token)
        self.assertFalse(s.valid(token))

    def test_lockout_after_failures(self):
        s = app.AdminSessions(fail_limit=3, fail_window=60)
        for t in range(3):
            self.assertFalse(s.locked("a", now=t))
            s.fail("a", now=t)
        self.assertTrue(s.locked("a", now=10))
        self.assertFalse(s.locked("b", now=10))
        self.assertFalse(s.locked("a", now=70))


class AdminHttpTest(unittest.TestCase):
    setUp = HttpTest.setUp
    call = HttpTest.call

    def login(self, password="pw"):
        status, headers, _ = self.call("POST", "/admin/api/login", {"username": "boss", "password": password},
                                       {"Content-Type": "application/json"})
        return status, headers

    def test_login_flow(self):
        self.store.set_admin("boss", "pw")
        self.store.add([record(1)], "9.9.9.9", now_ms=NOW)
        status, headers, raw = self.call("GET", "/admin")
        self.assertEqual(status, 200)
        self.assertIn("服刑日誌後臺", raw.decode())
        self.assertIn("nonce-", headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(self.call("GET", "/admin/api/records")[0], 401)
        self.assertEqual(self.call("GET", "/admin/api/records", headers={"Cookie": "pd_admin=forged"})[0], 401)

        self.assertEqual(self.login("wrong")[0], 401)
        status, headers = self.login()
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"]
        for part in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/admin"):
            self.assertIn(part, cookie)
        jar = {"Cookie": cookie.split(";")[0]}

        status, headers, raw = self.call("GET", "/admin/api/records?limit=10", headers=jar)
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        out = json.loads(raw)
        self.assertEqual((out["total"], out["rows"][0]["ip"]), (1, "9.9.9.9"))
        status, _, raw = self.call("GET", "/admin/api/people?by=ip", headers=jar)
        self.assertEqual(json.loads(raw)["rows"][0]["key"], "9.9.9.9")
        self.assertEqual(self.call("GET", "/admin/api/people?by=zzz", headers=jar)[0], 400)
        self.assertEqual(self.call("GET", "/admin/api/records?limit=9999", headers=jar)[0], 400)

        self.assertEqual(self.call("POST", "/admin/api/logout", b"", jar)[0], 204)
        self.assertEqual(self.call("GET", "/admin/api/me", headers=jar)[0], 401)
        # 公開的路徑照舊帶 CORS
        self.assertEqual(self.call("GET", "/api/health")[1]["Access-Control-Allow-Origin"], "*")

    def test_notices(self):
        self.store.set_admin("boss", "pw")
        json_h = {"Content-Type": "application/json"}
        self.assertEqual(json.loads(self.call("GET", "/api/notices")[2]), {"notices": []})
        # 沒登入不能發
        self.assertEqual(self.call("POST", "/admin/api/notices", {"title": "t", "body": "b"}, json_h)[0], 401)
        jar = {"Cookie": self.login()[1]["Set-Cookie"].split(";")[0], **json_h}

        status, _, raw = self.call("POST", "/admin/api/notices", {"title": "停機", "body": "今晚維修\n約一小時"}, jar)
        self.assertEqual(status, 200)
        first = json.loads(raw)["id"]
        second = json.loads(self.call("POST", "/admin/api/notices", {"title": "活動", "body": "雙倍"}, jar)[2])["id"]
        self.assertGreater(second, first)
        self.assertEqual(self.call("POST", "/admin/api/notices", {"title": "", "body": "x"}, jar)[0], 400)
        self.assertEqual(self.call("POST", "/admin/api/notices", {"title": "t", "body": "x" * 2001}, jar)[0], 400)

        status, headers, raw = self.call("GET", "/api/notices")
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        out = json.loads(raw)["notices"]
        self.assertEqual([n["id"] for n in out], [second, first])
        self.assertEqual(out[1]["body"], "今晚維修\n約一小時")
        self.assertEqual(set(out[0]), {"id", "title", "body", "at"})

        # 隱藏的不給網頁，後臺看得到
        self.assertEqual(self.call("POST", f"/admin/api/notices/{second}", {"hidden": True}, jar)[0], 200)
        self.assertEqual([n["id"] for n in json.loads(self.call("GET", "/api/notices")[2])["notices"]], [first])
        rows = json.loads(self.call("GET", "/admin/api/notices", headers=jar)[2])["rows"]
        self.assertEqual([(n["id"], n["hidden"]) for n in rows], [(second, True), (first, False)])
        self.assertEqual(self.call("POST", f"/admin/api/notices/{first}", {"title": "改過"}, jar)[0], 200)
        self.assertEqual(json.loads(self.call("GET", "/api/notices")[2])["notices"][0]["title"], "改過")
        self.assertEqual(self.call("POST", f"/admin/api/notices/{first}", {}, jar)[0], 400)
        self.assertEqual(self.call("POST", "/admin/api/notices/999", {"title": "x"}, jar)[0], 404)

        self.assertEqual(self.call("POST", f"/admin/api/notices/{first}/delete", b"", jar)[0], 204)
        self.assertEqual(self.call("POST", f"/admin/api/notices/{first}/delete", b"", jar)[0], 404)
        # 刪掉的號碼不會再用：網頁記的是看過的最大 id
        third = json.loads(self.call("POST", "/admin/api/notices", {"title": "新", "body": "c"}, jar)[2])["id"]
        self.assertGreater(third, second)

    def test_no_account_means_no_login(self):
        self.assertEqual(self.login("")[0], 401)

    def test_lockout(self):
        self.store.set_admin("boss", "pw")
        for _ in range(app.ADMIN_FAIL_LIMIT):
            self.assertEqual(self.login("wrong")[0], 401)
        self.assertEqual(self.login()[0], 429)


class ZakumRoomsTest(unittest.TestCase):
    """炎魔前置任務的局外組隊：代碼、加入、離開、同步進度。"""

    A, B, C = "a" * 64, "b" * 64, "c" * 64

    def setUp(self):
        self.rooms = app.ZakumRooms(ttl=100)
        # 時間一律用假的（預設 0），不然跟 sync 用的假時間差太多，大家都被當成離線
        join, leave = self.rooms.join, self.rooms.leave
        self.rooms.join = lambda owner, code, now=0: join(owner, code, now=now)
        self.rooms.leave = lambda owner, now=0: leave(owner, now=now)

    def sync(self, owner, now=0, **data):
        return self.rooms.sync(owner, data, now=now)

    def test_each_browser_gets_a_four_digit_code_and_keeps_the_one_it_asks_for(self):
        a = self.sync(self.A, code="1234")
        self.assertEqual((a["code"], a["room"], a["party"]), ("1234", "1234", False))
        b = self.sync(self.B, code="1234")      # 已經是別人的，換一組
        self.assertRegex(b["code"], r"^[1-9][0-9]{3}$")
        self.assertNotEqual(b["code"], "1234")
        self.assertEqual(self.sync(self.A, code="9999")["code"], "1234")   # 有了就不換

    def test_join_shares_progress_and_locks_until_leaving(self):
        a = self.sync(self.A, name="阿明", here="1-1區域", done=[280010010])
        b = self.sync(self.B, name="小華")
        self.sync(self.C)
        view = self.rooms.join(self.B, a["code"], now=1)
        self.assertTrue(view["party"])
        self.assertEqual([m["name"] for m in view["members"]], ["阿明", "小華"])   # 房主排第一
        self.assertEqual(view["members"][0]["done"], [280010010])
        self.assertTrue(view["members"][0]["host"])
        # 加入別人的人、被加入的房主都不能再加別人
        with self.assertRaises(app.Taken):
            self.rooms.join(self.B, self.sync(self.C)["code"])
        with self.assertRaises(app.Taken):
            self.rooms.join(self.A, self.sync(self.C)["code"])
        # 第三個人輸入隊員的代碼也是進同一間
        view = self.rooms.join(self.C, b["code"])
        self.assertEqual(view["room"], a["code"])
        self.assertEqual(len(view["members"]), 3)
        # 隊員離開：回自己的房間，可以再加別人
        self.assertFalse(self.rooms.leave(self.C)["party"])
        # 房主離開：解散
        self.rooms.leave(self.A)
        self.assertFalse(self.sync(self.B)["party"])
        self.assertEqual(self.rooms.join(self.B, self.sync(self.C)["code"])["room"], self.sync(self.C)["code"])

    def test_bad_input(self):
        a = self.sync(self.A)
        for code in ("12", "0123", 1234, None):
            with self.assertRaises(app.Invalid):
                self.rooms.join(self.B, code)
        with self.assertRaises(app.Invalid):
            self.rooms.join(self.A, a["code"])
        with self.assertRaises(LookupError):
            self.rooms.join(self.A, "1000" if a["code"] != "1000" else "1001")
        for done in ([1], "x", [True], [280010010] * 40):
            with self.assertRaises(app.Invalid):
                self.sync(self.A, done=done)
        with self.assertRaises(app.Invalid):
            self.sync(self.A, name="x" * 30)

    def test_room_is_capped(self):
        host = self.sync(self.A)["code"]
        for i in range(app.ZAKUM_ROOM_MAX - 1):
            self.rooms.join(f"{i:064x}", host)
        with self.assertRaises(app.Taken):
            self.rooms.join(self.B, host)

    def test_reset_clears_entire_party_and_rejects_stale_sync(self):
        a = self.sync(self.A, name="阿明", here="9-1", done=[280010090, 280010091])
        self.sync(self.B, name="小華", here="13-1", done=[280010130])
        self.rooms.join(self.B, a["code"], now=1)
        # A 按重置：A 與 B 的 done 與位置全部清空，reset 序號遞增為 1
        view = self.rooms.reset(self.A, now=2)
        self.assertEqual((view["reset"], view["resetBy"]), (1, "阿明"))
        self.assertEqual([m["done"] for m in view["members"]], [[], []])
        self.assertEqual([m["here"] for m in view["members"]], ["", ""])
        # B 尚未收到 reset=1，仍帶著舊 reset=0 與舊 done 同步：後端不把舊 done 寫回
        stale = self.sync(self.B, now=3, name="小華", here="13-1", done=[280010130], reset=0)
        self.assertEqual((stale["reset"], stale["resetBy"]), (1, "阿明"))
        self.assertEqual(next(m["done"] for m in stale["members"] if m["me"]), [])
        # B 套用 reset=1 後再送新的 done：正常寫入
        fresh = self.sync(self.B, now=4, name="小華", here="1-1", done=[280010010], reset=1)
        self.assertEqual(next(m["done"] for m in fresh["members"] if m["me"]), [280010010])

    def test_idle_players_drop_out_and_free_their_code(self):
        a = self.sync(self.A, code="4321")
        self.rooms.join(self.B, a["code"], now=0)
        view = self.sync(self.B, now=150)          # A 超過 100 秒沒同步
        self.assertFalse(view["party"])
        self.assertEqual(self.sync(self.C, now=150, code="4321")["code"], "4321")


class ZakumHttpTest(HttpTest):
    def test_sync_join_leave(self):
        h = {"Content-Type": "application/json"}
        ka, kb = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        status, _, raw = self.call("POST", "/api/zakum/sync", {"key": ka, "name": "阿明", "done": [280010010]}, h)
        self.assertEqual(status, 200)
        code = json.loads(raw)["code"]
        self.assertEqual(self.call("POST", "/api/zakum/sync", {"done": []}, h)[0], 400)    # 一定要金鑰
        self.assertEqual(self.call("POST", "/api/zakum/join", {"key": kb, "code": "abcd"}, h)[0], 400)
        status, _, raw = self.call("POST", "/api/zakum/join", {"key": kb, "code": code}, h)
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(raw)["members"]), 2)
        status, _, raw = self.call("POST", "/api/zakum/reset", {"key": kb}, h)
        self.assertEqual(status, 200)
        reset_view = json.loads(raw)
        self.assertEqual(reset_view["reset"], 1)
        self.assertEqual([m["done"] for m in reset_view["members"]], [[], []])
        self.assertEqual(self.call("POST", "/api/zakum/join", {"key": kb, "code": code}, h)[0], 409)
        status, _, raw = self.call("POST", "/api/zakum/leave", {"key": kb}, h)
        self.assertFalse(json.loads(raw)["party"])
