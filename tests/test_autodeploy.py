"""後端自動部署（server/autodeploy.py）：什麼時候部署、失敗時有沒有換回舊版。對外的動作都換成假的。"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import autodeploy  # noqa: E402

OLD = "a" * 40
NEW = "b" * 40
OLD_APP = b"print('old')\n"
NEW_APP = b"print('new')\n"
NAMES = b'{"jobs": []}\n'


class FakeDeployer(autodeploy.Deployer):
    def __init__(self, home: Path, **kwargs) -> None:
        super().__init__(home, **kwargs)
        self.latest = NEW
        self.compare_status_val = "ahead"
        self.compare_error: Exception | None = None
        self.commits_by_sha: dict[str, list[dict]] = {}
        self.files = {NEW: {"app.py": NEW_APP, "names.json": NAMES, "autodeploy.py": b"# self\n"}}
        self.smoke_error: str | None = None
        self.health_after_restart = True
        self.calls: list[str] = []
        self.notes: list[str] = []
        self.api_calls = 0

    def api(self, path: str):
        self.api_calls += 1
        if "/compare/" in path:
            if self.compare_error is not None:
                raise self.compare_error
            return {"status": self.compare_status_val}
        if "/commits?sha=" in path:
            sha = path.split("sha=", 1)[1].split("&", 1)[0]
            return self.commits_by_sha.get(sha, [])
        return {"workflow_runs": [{"head_sha": self.latest, "head_commit": {"message": "v1.0.0: test\n\nbody"}}]}

    def raw(self, sha: str, name: str) -> bytes:
        return self.files[sha][name]

    def systemctl(self, action: str) -> None:
        self.calls.append(action)

    def healthy(self, port: int, wait: float) -> bool:
        # 換回舊版之後一律健康；新版看設定
        if self.calls and self.calls[-1] == "start":
            return True
        return self.health_after_restart

    def smoke(self, folder: Path) -> str | None:
        assert (folder / "app.py").read_bytes() == self.files[self.latest]["app.py"]
        return self.smoke_error

    def notify(self, text: str) -> None:
        self.notes.append(text)


class AutodeployTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        (self.home / "app.py").write_bytes(OLD_APP)
        (self.home / "names.json").write_bytes(NAMES)
        (self.home / "autodeploy.py").write_bytes(b"# self\n")
        (self.home / "data").mkdir()
        db = sqlite3.connect(self.home / "data" / "records.db")
        db.execute("CREATE TABLE t (v TEXT)")
        db.execute("INSERT INTO t VALUES ('before')")
        db.commit()
        db.close()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def deployer(self, state: dict | None = {"sha": OLD}, **kwargs) -> FakeDeployer:
        d = FakeDeployer(self.home, **kwargs)
        if state is not None:
            d.state_dir.mkdir(parents=True, exist_ok=True)
            d.state_path.write_text(json.dumps(state), encoding="utf-8")
        return d

    def state(self) -> dict:
        return json.loads((self.home / "autodeploy" / "state.json").read_text(encoding="utf-8"))

    def rows(self) -> list[str]:
        db = sqlite3.connect(self.home / "data" / "records.db")
        try:
            return [r[0] for r in db.execute("SELECT v FROM t")]
        finally:
            db.close()

    def test_first_run_only_records_the_commit(self) -> None:
        d = self.deployer(state=None)
        self.assertEqual(d.run(), 0)
        self.assertEqual(self.state()["sha"], NEW)
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)
        self.assertEqual(d.calls, [])

    def test_same_commit_does_nothing(self) -> None:
        d = self.deployer(state={"sha": NEW})
        self.assertEqual(d.run(), 0)
        self.assertEqual(d.api_calls, 1)
        self.assertEqual(d.calls, [])

    def test_older_commit_is_ignored(self) -> None:
        d = self.deployer()
        d.compare_status_val = "behind"
        self.assertEqual(d.run(), 0)
        self.assertEqual(self.state()["sha"], OLD)
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)

    def test_compare_422_falls_back_to_commit_history(self) -> None:
        # /compare 遇到大型 commit 算 diff 逾時（HTTP 422）時改查 commits 歷史，仍然能正確判斷前後
        d = self.deployer()
        d.compare_error = urllib.error.HTTPError("https://api.github.com/compare", 422, "Unprocessable Entity", {}, None)
        d.commits_by_sha = {NEW: [{"sha": NEW}, {"sha": OLD}]}
        self.assertEqual(d.run(), 0)
        self.assertEqual((self.home / "app.py").read_bytes(), NEW_APP)
        self.assertEqual(self.state()["result"], "deployed")

        # 若新抓到的其實比上次處理的還舊，422 退路一樣會擋掉
        d2 = self.deployer(state={"sha": OLD})
        (self.home / "app.py").write_bytes(OLD_APP)
        d2.compare_error = urllib.error.HTTPError("https://api.github.com/compare", 422, "Unprocessable Entity", {}, None)
        d2.commits_by_sha = {NEW: [{"sha": NEW}], OLD: [{"sha": OLD}, {"sha": NEW}]}
        self.assertEqual(d2.run(), 0)
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)
        self.assertEqual(self.state()["sha"], OLD)

    def test_unchanged_backend_just_records_the_commit(self) -> None:
        d = self.deployer()
        d.files[NEW]["app.py"] = OLD_APP
        self.assertEqual(d.run(), 0)
        self.assertEqual((self.state()["sha"], self.state()["result"]), (NEW, "unchanged"))
        self.assertEqual(d.calls, [])

    def test_deploys_backs_up_and_restarts(self) -> None:
        d = self.deployer()
        self.assertEqual(d.run(), 0)
        self.assertEqual((self.home / "app.py").read_bytes(), NEW_APP)
        self.assertEqual(d.calls, ["restart"])
        self.assertEqual(self.state()["result"], "deployed")
        self.assertEqual(self.state()["deployed"], NEW)
        backups = list((self.home / "autodeploy" / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "app.py").read_bytes(), OLD_APP)
        self.assertTrue((backups[0] / "records.db").exists())
        self.assertTrue(d.notes[0].startswith("✅"))

    def test_dry_run_changes_nothing(self) -> None:
        d = self.deployer(dry_run=True)
        self.assertEqual(d.run(), 0)
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)
        self.assertEqual(self.state()["sha"], OLD)
        self.assertEqual(d.calls, [])

    def test_syntax_error_never_touches_the_service(self) -> None:
        d = self.deployer()
        d.files[NEW]["app.py"] = b"def broken(:\n"
        self.assertEqual(d.run(), 1)
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)
        self.assertEqual(d.calls, [])
        self.assertEqual(self.state()["result"], "failed")
        self.assertEqual(self.state()["sha"], NEW)   # 不會每一輪重試同一個壞掉的 commit

    def test_failed_smoke_test_never_touches_the_service(self) -> None:
        d = self.deployer()
        d.smoke_error = "新版本試跑沒有回應"
        self.assertEqual(d.run(), 1)
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)
        self.assertEqual(d.calls, [])
        self.assertTrue(d.notes[0].startswith("⚠️"))

    def test_unhealthy_restart_rolls_back_files_and_database(self) -> None:
        d = self.deployer()
        d.health_after_restart = False
        original_restart = d.systemctl

        def restart_and_break_db(action: str) -> None:
            original_restart(action)
            if action == "restart":   # 新版改壞了資料檔
                db = sqlite3.connect(self.home / "data" / "records.db")
                db.execute("DELETE FROM t")
                db.commit()
                db.close()
        d.systemctl = restart_and_break_db
        self.assertEqual(d.run(), 1)
        self.assertEqual(d.calls, ["restart", "stop", "start"])
        self.assertEqual((self.home / "app.py").read_bytes(), OLD_APP)
        self.assertEqual(self.rows(), ["before"])
        self.assertEqual(self.state()["result"], "failed")
        self.assertEqual(self.state()["deployed"], OLD)

    def test_keeps_only_the_latest_backups(self) -> None:
        d = self.deployer()
        for i in range(autodeploy.KEEP_BACKUPS + 3):
            (d.backup_dir / f"20200101-00000{i}-old").mkdir(parents=True)
        d.run()
        self.assertEqual(len(list(d.backup_dir.iterdir())), autodeploy.KEEP_BACKUPS)

    def test_updates_itself(self) -> None:
        d = self.deployer()
        d.files[NEW]["autodeploy.py"] = b"# self v2\n"
        d.run()
        self.assertEqual((self.home / "autodeploy.py").read_bytes(), b"# self v2\n")

    def test_unit_files_are_in_the_repo(self) -> None:
        for name in ("autodeploy.py", "prisondiary-autodeploy.service", "prisondiary-autodeploy.timer"):
            self.assertTrue((SERVER / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
