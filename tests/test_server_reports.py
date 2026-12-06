"""後端：回報的處理狀態、雙方的對話、已讀與紅點，以及「我的回報」與後臺回報分頁的 HTTP。"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

from test_server import JPEG, NOW, PNG, HttpTest, app, key, make_store, record


def report(**over) -> dict:
    base = {"version": "0.59.5", "note": "經驗值讀不到", "log": "log", "frame": JPEG, "attachments": [JPEG],
            "state": {"character": "阿明", "mapName": "死亡森林"}, "crops": {"exp": PNG}}
    base.update(over)
    return app.validate_snapshot(base, report=True)


class ReportStoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.store = make_store(snap_dir=self.dir / "snapshots")
        self.addCleanup(self.store.close)
        self.me = app.owner_of(key(1))
        self.code = self.store.add_snapshot(report(), self.me, "::1", NOW)

    def test_admin_thread_lists_the_reporters_characters(self):
        self.store.add([record(1), record(2, character="小美", endAt=NOW - 1), record(3, character="阿明", endAt=NOW - 2)],
                       "::1", NOW, owner=self.me)
        self.store.add([record(4, character="路人")], "::1", NOW, owner=app.owner_of(key(2)))
        self.assertEqual(self.store.report_thread(self.code, admin=True)["characters"], ["小美", "阿明"])
        self.assertNotIn("characters", self.store.report_thread(self.code, self.me))

    def test_new_report_is_sent_and_unread_for_the_developer_only(self):
        mine = self.store.my_reports(self.me)
        self.assertEqual(mine["unread"], 0)
        row = mine["reports"][0]
        self.assertEqual((row["code"], row["status"], row["note"], row["character"], row["mapName"], row["unread"]),
                         (self.code, "sent", "經驗值讀不到", "阿明", "死亡森林", False))
        self.assertEqual(self.store.admin_unread(), 1)
        self.store.report_thread(self.code, admin=True)          # 開發者打開過就不算新的
        self.assertEqual(self.store.admin_unread(), 0)

    def test_someone_else_cannot_see_or_reply(self):
        other = app.owner_of(key(2))
        self.assertEqual(self.store.my_reports(other)["reports"], [])
        self.assertIsNone(self.store.report_thread(self.code, other))
        self.assertIsNone(self.store.add_message(self.code, "user", "hi", [], "::1", owner=other))
        self.assertIsNone(self.store.report_file(self.code, "frame.jpg", other))

    def test_status_change_and_reply_light_up_the_user(self):
        self.store.report_thread(self.code, admin=True)
        message = self.store.set_report_status(self.code, "working", now_ms=NOW + 1)
        self.assertEqual((message["author"], message["body"]), ("system", "狀態改成「處理中」"))
        self.assertEqual(self.store.set_report_status(self.code, "working"), {})     # 沒變不留訊息
        self.store.add_message(self.code, "dev", "可以再截一張圖嗎？", [], "::1", now_ms=NOW + 2)
        mine = self.store.my_reports(self.me)
        self.assertEqual((mine["unread"], mine["reports"][0]["status"], mine["reports"][0]["messages"]), (1, "working", 2))
        self.assertEqual(self.store.admin_unread(), 0)            # 自己寫的不算開發者的未讀
        thread = self.store.report_thread(self.code, self.me)
        self.assertEqual([m["author"] for m in thread["messages"]], ["system", "dev"])
        self.assertEqual(self.store.my_reports(self.me)["unread"], 0)

    def test_user_reply_with_images_lights_up_the_developer(self):
        self.store.report_thread(self.code, admin=True)
        jpeg = app._blob(JPEG, app.JPEG_MAGIC, 100, "x")
        message = self.store.add_message(self.code, "user", "補一張", [jpeg, jpeg], "::1", owner=self.me, now_ms=NOW + 1)
        self.assertEqual(message["files"], [f"m{message['id']}-1.jpg", f"m{message['id']}-2.jpg"])
        self.assertEqual(self.store.report_file(self.code, message["files"][0], self.me), jpeg)
        self.assertEqual(self.store.admin_unread(), 1)
        self.assertEqual(self.store.my_reports(self.me)["unread"], 0)  # 自己的訊息不亮自己的紅點
        rows = self.store.admin_reports()["rows"]
        self.assertTrue(rows[0]["unread"])

    def test_done_with_fixed_version(self):
        message = self.store.set_report_status(self.code, "done", "0.59.5")
        self.assertIn("已在 v0.59.5 修正", message["body"])
        self.assertEqual(self.store.my_reports(self.me)["reports"][0]["fixedIn"], "0.59.5")
        for status, fixed in (("working", "0.59.5"), ("done", "abc"), ("nope", "")):
            with self.subTest(status=status, fixed=fixed), self.assertRaises(app.Invalid):
                self.store.set_report_status(self.code, status, fixed)

    def test_user_only_gets_frame_and_their_own_pictures(self):
        self.assertIsNotNone(self.store.report_file(self.code, "frame.jpg", self.me))
        self.assertIsNotNone(self.store.report_file(self.code, "attach-1.jpg", self.me))
        for name in ("state.json", "report.txt", "exp.png", "../x.jpg", "m99-1.jpg"):
            with self.subTest(name=name):
                self.assertIsNone(self.store.report_file(self.code, name, self.me))
        self.assertIsNotNone(self.store.report_file(self.code, "exp.png"))     # 開發者都拿得到
        thread = self.store.report_thread(self.code, self.me)
        self.assertEqual(sorted(thread["files"]), ["attach-1.jpg", "frame.jpg"])
        self.assertNotIn("state", thread)

    def test_daily_limit_for_user_messages(self):
        with unittest.mock.patch.object(app, "MESSAGE_DAILY", 2):
            self.store.add_message(self.code, "user", "1", [], "::1", owner=self.me, now_ms=NOW + 1)
            self.store.add_message(self.code, "user", "2", [], "::1", owner=self.me, now_ms=NOW + 2)
            with self.assertRaises(app.Busy):
                self.store.add_message(self.code, "user", "3", [], "::1", owner=self.me, now_ms=NOW + 3)
            self.store.add_message(self.code, "dev", "開發者不受限", [], "::1", now_ms=NOW + 4)

    def test_validate_message(self):
        self.assertEqual(app.validate_message({"body": " 嗨 \n"})[0], "嗨")
        for bad in ({}, {"body": "   "}, {"body": "x" * 1001}, {"body": "a", "attachments": [JPEG] * 4},
                    {"body": "a", "attachments": [PNG]}):
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(app.Invalid):
                app.validate_message(bad)


class ReportMigrationTest(unittest.TestCase):
    def test_old_database_gets_status_and_map_name(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "records.db"
            snaps = Path(folder) / "snapshots"
            (snaps / "ABCDEF").mkdir(parents=True)
            (snaps / "ABCDEF" / "state.json").write_text(json.dumps({"mapName": "天空之塔"}), encoding="utf-8")
            con = sqlite3.connect(db)
            con.executescript("""CREATE TABLE snapshots (code TEXT PRIMARY KEY, kind TEXT NOT NULL, uid TEXT,
                reason TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', character TEXT NOT NULL DEFAULT '',
                version TEXT NOT NULL, reporter TEXT NOT NULL, ip TEXT NOT NULL, created_at INTEGER NOT NULL,
                bytes INTEGER NOT NULL, files TEXT NOT NULL) WITHOUT ROWID;""")
            con.execute("INSERT INTO snapshots VALUES ('ABCDEF', 'report', NULL, '', '', '阿明', '0.59.4', 'me', '::1',"
                        " ?, 10, 'state.json')", (NOW,))
            con.commit()
            con.close()
            store = make_store(db)
            try:
                mine = store.my_reports("me")["reports"][0]
                self.assertEqual((mine["status"], mine["mapName"]), ("sent", "天空之塔"))
                self.assertEqual(store.admin_unread(), 0)        # 上線前的回報當作看過了
            finally:
                store.close()


class ReportHttpTest(unittest.TestCase):
    call = HttpTest.call

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = make_store(snap_dir=Path(folder.name) / "snapshots")
        self.server = app.make_server("127.0.0.1", 0, self.store, app.RateLimiter(limit=1000))
        self.server.RequestHandlerClass.log_message = lambda *args: None
        self.server.RequestHandlerClass.discord = staticmethod(lambda: None)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.json = {"Content-Type": "application/json"}

        def stop():
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)
            self.store.close()
        self.addCleanup(stop)

    def post(self, path, body, headers=None):
        status, _, raw = self.call("POST", path, body, {**self.json, **(headers or {})})
        return status, raw

    def test_user_and_developer_talk(self):
        self.store.set_admin("boss", "pw")
        status, raw = self.post("/api/reports", {"key": key(1), "version": "0.59.5", "note": "壞了", "log": "",
                                                 "state": {"mapName": "死亡森林"}, "frame": JPEG})
        code = json.loads(raw)["code"]
        status, raw = self.post("/api/reports/mine", {"key": key(1)})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["reports"][0]["code"], code)
        self.assertEqual(json.loads(self.post("/api/reports/mine", {"key": key(2)})[1])["reports"], [])
        self.assertEqual(self.post("/api/reports/mine", {})[0], 400)            # 一定要帶金鑰
        self.assertEqual(self.post("/api/reports/thread", {"key": key(2), "code": code})[0], 404)
        self.assertEqual(self.post("/api/reports/thread", {"key": key(1), "code": "bad"})[0], 400)

        status, raw = self.post("/api/reports/file", {"key": key(1), "code": code, "name": "frame.jpg"})
        self.assertEqual((status, raw[:3]), (200, app.JPEG_MAGIC))
        self.assertEqual(self.post("/api/reports/file", {"key": key(1), "code": code, "name": "state.json"})[0], 404)

        # 後臺：要登入
        self.assertEqual(self.call("GET", "/admin/api/reports")[0], 401)
        self.assertEqual(self.post(f"/admin/api/reports/{code}/reply", {"body": "x"})[0], 401)
        jar = {"Cookie": self.call("POST", "/admin/api/login", {"username": "boss", "password": "pw"},
                                   self.json)[1]["Set-Cookie"].split(";")[0]}
        self.assertEqual(json.loads(self.call("GET", "/admin/api/unread", headers=jar)[2]), {"reports": 1})
        out = json.loads(self.call("GET", "/admin/api/reports", headers=jar)[2])
        self.assertEqual((out["unread"], out["rows"][0]["code"], out["rows"][0]["unread"]), (1, code, True))
        status, _, raw = self.call("GET", f"/admin/api/reports/{code}", headers=jar)
        detail = json.loads(raw)
        self.assertEqual((status, detail["note"], "state" in detail), (200, "壞了", True))
        self.assertEqual(json.loads(self.call("GET", "/admin/api/unread", headers=jar)[2]), {"reports": 0})
        status, headers, raw = self.call("GET", f"/admin/api/reports/{code}/files/state.json", headers=jar)
        self.assertEqual((status, json.loads(raw)["mapName"]), (200, "死亡森林"))
        self.assertEqual(self.call("GET", f"/admin/api/reports/{code}/files/nope.jpg", headers=jar)[0], 404)
        self.assertIn("img-src 'self'", self.call("GET", "/admin")[1]["Content-Security-Policy"])

        status, raw = self.post(f"/admin/api/reports/{code}/status", {"status": "done", "fixedIn": "v0.59.5"}, jar)
        self.assertEqual(status, 200)
        self.assertIn("v0.59.5", json.loads(raw)["message"]["body"])
        self.assertEqual(self.post(f"/admin/api/reports/{code}/status", {"status": "zzz"}, jar)[0], 400)
        self.assertEqual(self.post(f"/admin/api/reports/{code}/reply", {"body": "修好了", "attachments": [JPEG]}, jar)[0], 200)
        self.assertEqual(self.post("/admin/api/reports/ZZZZZZ/reply", {"body": "x"}, jar)[0], 404)

        mine = json.loads(self.post("/api/reports/mine", {"key": key(1)})[1])
        self.assertEqual((mine["unread"], mine["reports"][0]["status"]), (1, "done"))
        thread = json.loads(self.post("/api/reports/thread", {"key": key(1), "code": code})[1])
        self.assertEqual([m["author"] for m in thread["messages"]], ["system", "dev"])
        dev_pic = thread["messages"][1]["files"][0]
        self.assertEqual(self.post("/api/reports/file", {"key": key(1), "code": code, "name": dev_pic})[0], 200)
        self.assertEqual(json.loads(self.post("/api/reports/mine", {"key": key(1)})[1])["unread"], 0)

        # 使用者補充：轉發到 Discord，開發者那邊亮紅點
        sent = threading.Event()
        self.server.RequestHandlerClass.discord = staticmethod(lambda: "https://discord.com/api/webhooks/1/abc")
        with unittest.mock.patch.object(app, "relay_reply_to_discord", lambda *a: sent.set()):
            status, raw = self.post("/api/reports/reply", {"key": key(1), "code": code, "body": "還是會"})
            self.assertTrue(sent.wait(5))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(self.call("GET", "/admin/api/unread", headers=jar)[2]), {"reports": 1})
        self.assertEqual(self.post("/api/reports/reply", {"key": key(1), "code": code, "body": ""})[0], 400)
        self.assertEqual(self.post("/api/reports/reply", {"key": key(2), "code": code, "body": "x"})[0], 404)

    def test_discord_reply_message(self):
        payload, files = app.discord_reply_message("ABC234", "@everyone 還是會\n第二行", [b"\xff\xd8\xffx"])
        self.assertIn("#ABC234", payload["content"])
        self.assertIn("> 第二行", payload["content"])
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual([f[0] for f in files], ["reply-1.jpg"])


if __name__ == "__main__":
    unittest.main()
