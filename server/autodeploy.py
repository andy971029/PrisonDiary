#!/usr/bin/env python3
"""後端自動部署：在主機上由 systemd timer（prisondiary-autodeploy.timer）每 5 分鐘跑一次。

只用標準函式庫。主機不開任何對外的連線，也不放任何 token：repo 是公開的，
直接用不登入的 GitHub API 查、從 raw.githubusercontent.com 下載。

每一輪：
1. 查 main 最近一次「整個成功」的 GitHub Actions（pages.yml，測試沒過不會成功）。
   跟上次處理過的 commit 一樣就結束；比上次舊（例如重跑了舊的 run）也不動。
2. 下載那個 commit 的 server/app.py 與 server/names.json，跟主機上的比；沒變就只記下 commit。
3. 有變：先檢查語法，再用新程式開一個空資料檔的後端試跑（另一個 port），health 回得來才繼續。
4. 備份現在的 app.py、names.json 與資料檔（sqlite3 的 backup()，只留最近幾份），換上新檔，重啟服務。
5. 重啟後 health 回不來就停服務、換回舊檔與舊資料檔，再啟動。
6. 結果寫進 journal，有設 Discord webhook（app.py 旁邊的 discord_webhook.txt）就也發一則。
7. 這支程式自己（server/autodeploy.py）有新版也順便換掉，下一輪生效。

部署失敗的 commit 會記下來不再重試，等下一個新 commit。第一次跑只記下目前的 commit，不動服務。

  python3 autodeploy.py              # timer 跑的就是這個
  python3 autodeploy.py --dry-run    # 只說會做什麼，不改任何東西
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = "andy971029/PrisonDiary"
WORKFLOW = "pages.yml"
BRANCH = "main"
SERVICE = "prisondiary-api"
PORT = 8787
SMOKE_PORT = 8797
FILES = ("app.py", "names.json")      # repo 的 server/ 底下，放到主機上 app.py 的旁邊
SELF_NAME = "autodeploy.py"
KEEP_BACKUPS = 5
USER_AGENT = "PrisonDiary-autodeploy (https://github.com/andy971029/PrisonDiary)"
API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
DISCORD_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")


def log(message: str) -> None:
    print(message, flush=True)


class DeployError(Exception):
    """新版本沒有部署成功（已經換回舊版或根本沒動到服務）。"""


class Deployer:
    def __init__(self, home: Path, dry_run: bool = False) -> None:
        self.home = home                              # ~/prisondiary-api
        self.dry_run = dry_run
        self.state_dir = home / "autodeploy"
        self.state_path = self.state_dir / "state.json"
        self.backup_dir = self.state_dir / "backups"
        self.db = home / "data" / "records.db"
        self.self_path = home / SELF_NAME

    # ---- 對外的動作：測試會換成假的 ----

    def http(self, url: str, accept: str | None = None) -> bytes:
        headers = {"User-Agent": USER_AGENT}
        if accept:
            headers["Accept"] = accept
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
            return response.read()

    def api(self, path: str):
        return json.loads(self.http(API + path, "application/vnd.github+json"))

    def compare_status(self, seen: str, sha: str) -> str:
        """比較 sha 與上次處理的 seen 誰新；/compare 遇到大型 commit 算 diff 逾時（HTTP 422）時改查提交歷史。"""
        try:
            return self.api(f"/repos/{REPO}/compare/{seen}...{sha}").get("status") or ""
        except urllib.error.HTTPError as err:
            if err.code != 422:
                raise
        ancestors = self.api(f"/repos/{REPO}/commits?sha={sha}&per_page=100")
        if isinstance(ancestors, list) and any(c.get("sha") == seen for c in ancestors):
            return "ahead"
        old_ancestors = self.api(f"/repos/{REPO}/commits?sha={seen}&per_page=100")
        if isinstance(old_ancestors, list) and any(c.get("sha") == sha for c in old_ancestors):
            return "behind"
        new_date = ((self.api(f"/repos/{REPO}/git/commits/{sha}").get("committer") or {}).get("date") or "")
        old_date = ((self.api(f"/repos/{REPO}/git/commits/{seen}").get("committer") or {}).get("date") or "")
        return "behind" if new_date and old_date and new_date <= old_date else "diverged"

    def raw(self, sha: str, name: str) -> bytes:
        return self.http(f"{RAW}/{REPO}/{sha}/server/{name}")

    def systemctl(self, action: str) -> None:
        subprocess.run(["systemctl", "--user", action, SERVICE], check=True, timeout=60)

    def healthy(self, port: int, wait: float) -> bool:
        deadline = time.monotonic() + wait
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as response:
                    if json.loads(response.read()).get("ok") is True:
                        return True
            except (OSError, ValueError):
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(1)

    def smoke(self, folder: Path) -> str | None:
        """用 folder 裡的新程式開一個空資料檔的後端，health 回得來就回 None，不然回錯誤訊息。"""
        proc = subprocess.Popen(
            [sys.executable, str(folder / "app.py"), "--port", str(SMOKE_PORT),
             "--db", str(folder / "smoke" / "records.db"), "--names", str(folder / "names.json")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 30
            ok = False
            # 程式一結束就不用再等
            while not ok and proc.poll() is None and time.monotonic() < deadline:
                ok = self.healthy(SMOKE_PORT, 0)
                if not ok:
                    time.sleep(1)
        finally:
            proc.terminate()
            try:
                output = proc.communicate(timeout=10)[0]
            except subprocess.TimeoutExpired:
                proc.kill()
                output = proc.communicate()[0]
        if ok:
            return None
        return "新版本試跑沒有回應：" + output.decode("utf-8", "replace")[-800:]

    def notify(self, text: str) -> None:
        """有設 Discord webhook 就發一則；失敗只寫 log。"""
        url = os.environ.get("PRISONDIARY_DISCORD_WEBHOOK", "").strip()
        if not url:
            try:
                url = (self.home / "discord_webhook.txt").read_text(encoding="utf-8").strip()
            except OSError:
                return
        if not url.startswith(DISCORD_PREFIXES):
            return
        body = json.dumps({"content": text[:1900]}).encode("utf-8")
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": USER_AGENT})
        try:
            urllib.request.urlopen(request, timeout=20).close()
        except Exception as err:  # noqa: BLE001 - 通知失敗不影響部署
            log(f"Discord 通知失敗：{err}")

    # ---- 狀態與檔案 ----

    def load_state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_state(self, state: dict) -> None:
        if self.dry_run:
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    @staticmethod
    def read(path: Path) -> bytes | None:
        try:
            return path.read_bytes()
        except OSError:
            return None

    @staticmethod
    def write(path: Path, data: bytes) -> None:
        """先寫成暫存檔再換名字，服務不會讀到寫一半的檔。"""
        tmp = path.with_name(path.name + ".new")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    @staticmethod
    def check(files: dict[str, bytes]) -> None:
        compile(files["app.py"], "app.py", "exec")
        json.loads(files["names.json"])

    def backup(self, label: str) -> Path:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        folder = self.backup_dir / f"{stamp}-{label}"
        folder.mkdir(parents=True)
        for name in FILES:
            if (self.home / name).exists():
                shutil.copy2(self.home / name, folder / name)
        if self.db.exists():
            copy_db(self.db, folder / "records.db")
        # 名字開頭是時間，照名字排就是由舊到新
        for old in sorted(p for p in self.backup_dir.iterdir() if p.is_dir())[:-KEEP_BACKUPS]:
            shutil.rmtree(old, ignore_errors=True)
        return folder

    def restore(self, folder: Path) -> bool:
        """停服務、換回備份的檔案與資料檔，再啟動；回傳舊版有沒有起來。"""
        try:
            self.systemctl("stop")
        except (OSError, subprocess.SubprocessError) as err:
            log(f"停止服務失敗：{err}")
        for name in FILES:
            data = self.read(folder / name)
            if data is not None:
                self.write(self.home / name, data)
        if (folder / "records.db").exists():
            copy_db(folder / "records.db", self.db)
        try:
            self.systemctl("start")
        except (OSError, subprocess.SubprocessError) as err:
            log(f"啟動服務失敗：{err}")
            return False
        return self.healthy(PORT, 40)

    # ---- 主流程 ----

    def run(self) -> int:
        state = self.load_state()
        runs = self.api(f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs"
                        f"?branch={BRANCH}&status=success&per_page=1").get("workflow_runs") or []
        if not runs:
            log("還沒有成功的 Actions，不做事")
            return 0
        sha = runs[0]["head_sha"]
        title = ((runs[0].get("head_commit") or {}).get("message") or "").splitlines()[0:1]
        title = title[0] if title else ""
        seen = state.get("sha")
        if sha == seen:
            return 0

        new = {name: self.raw(sha, name) for name in FILES}
        changed = [name for name in FILES if self.read(self.home / name) != new[name]]

        if seen is None:
            log(f"第一次執行：記下 {sha[:7]}，不動服務" +
                (f"（主機上的 {'、'.join(changed)} 跟它不一樣，請自己確認）" if changed else "（跟主機上的一樣）"))
            self.save_state({"sha": sha, "result": "baseline", "at": now_text()})
            return 0

        status = self.compare_status(seen, sha)
        if status in ("behind", "identical"):
            log(f"{sha[:7]} 不比上次處理的 {seen[:7]} 新（{status}），不動")
            return 0

        if self.dry_run:
            log(f"[dry-run] {seen[:7]} → {sha[:7]} {title}：" +
                (f"會部署 {'、'.join(changed)}" if changed else "後端沒變，只會記下 commit"))
            return 0

        code = 0
        if not changed:
            log(f"{sha[:7]} {title}：後端沒變")
            result = "unchanged"
        else:
            try:
                self.deploy(sha, title, new, changed, state.get("deployed") or seen)
                result = "deployed"
            except DeployError as err:
                log(str(err))
                self.notify(f"⚠️ 後端自動部署失敗 {sha[:7]} {title}\n{err}")
                result = "failed"
                code = 1
        self.save_state({"sha": sha, "result": result, "at": now_text(),
                         "deployed": sha if result != "failed" else state.get("deployed") or seen})
        self.update_self(sha)
        return code

    def deploy(self, sha: str, title: str, new: dict[str, bytes], changed: list[str], old: str) -> None:
        log(f"部署 {old[:7]} → {sha[:7]} {title}（{'、'.join(changed)}）")
        try:
            self.check(new)
        except (SyntaxError, ValueError) as err:
            raise DeployError(f"新版本檢查沒過，服務沒動：{err}") from None
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.state_dir) as tmp:
            folder = Path(tmp)
            for name, data in new.items():
                (folder / name).write_bytes(data)
            error = self.smoke(folder)
        if error:
            raise DeployError(error + "\n服務沒動")

        backup = self.backup(old[:7])
        log(f"已備份到 {backup}")
        for name in changed:
            self.write(self.home / name, new[name])
        try:
            self.systemctl("restart")
            ok = self.healthy(PORT, 40)
        except (OSError, subprocess.SubprocessError) as err:
            log(f"重啟失敗：{err}")
            ok = False
        if ok:
            log(f"部署完成 {sha[:7]}")
            self.notify(f"✅ 後端已自動部署 {sha[:7]} {title}")
            return
        back = self.restore(backup)
        raise DeployError(f"新版本重啟後沒有回應，已換回 {old[:7]}" + ("" if back else "，但舊版也沒起來，請上主機看"))

    def update_self(self, sha: str) -> None:
        try:
            data = self.raw(sha, SELF_NAME)
            if data == self.read(self.self_path):
                return
            compile(data, SELF_NAME, "exec")
        except (OSError, SyntaxError, ValueError) as err:
            log(f"沒有更新 {SELF_NAME}：{err}")
            return
        self.write(self.self_path, data)
        log(f"{SELF_NAME} 已更新，下一輪生效")


def copy_db(src: Path, dst: Path) -> None:
    """用 sqlite3 的 backup()，服務跑著（WAL 模式）也能拿到完整的一份。"""
    source = sqlite3.connect(src)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def now_text() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="服刑日誌後端：自動部署 main 上測試通過的版本")
    parser.add_argument("--home", default=str(Path(__file__).resolve().parent),
                        help="app.py 所在的資料夾（預設是這支程式的資料夾）")
    parser.add_argument("--dry-run", action="store_true", help="只說會做什麼，不改任何東西")
    args = parser.parse_args(argv)
    try:
        return Deployer(Path(args.home), dry_run=args.dry_run).run()
    except (urllib.error.URLError, OSError, ValueError, KeyError) as err:
        # 連不到 GitHub 之類的暫時問題：沒記下 commit，下一輪再試
        log(f"這一輪沒做完，下一輪再試：{err}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
