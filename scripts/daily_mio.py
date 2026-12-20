"""每天從 maplestory.io 補紙娃娃還沒有的時裝、髮型、臉型，有新的就自動發版（Windows 工作排程器每天 16:00 跑）。

排程用 ``python scripts/daily_mio.py --install`` 登記（工作名稱 ``PrisonDiary 每日補紙娃娃``，電腦沒開著的話開機後補跑），
``--uninstall`` 拿掉，``--dry-run`` 只看 io 最新的版本與要抓幾件、不抓也不改檔案。過程記在 ``.cache/daily_mio.log``。

步驟：

1. 先確認可以安全地自動提交：在 main、跟 GitHub 同步，而且這次會動到的檔案（紙娃娃資料、版號、更新公告）
   都沒有還沒提交的修改；不符合就記一行、什麼都不做（可能有人正在改）。
2. 問 io 台版（TWMS）最新、已經有圖的版本。比紙娃娃現在用的新，就先把舊版本抓過的檔案連到新版本的資料夾
   （硬連結，不佔空間），只抓新出的那些。
3. ``fetch_avatar_mio.py`` 抓紙娃娃還沒有的（同時 2 條連線、退避重試，跟手動跑一樣）。沒抓到新的就結束，
   平常的一天只打 io 一次（版本清單）。
4. ``import_avatar_mio.py`` 轉檔、併進 ``web/avatar.json``，跑全部測試；沒過就把紙娃娃資料還原、不發布。
5. 升版號、加一則更新公告、``publish_avatar.py`` 推紙娃娃的 repo，提交並推送主站（GitHub Actions 測試過了才部署）。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fetch_avatar_mio import API, cache_dir  # noqa: E402
from update_data import WEB, add_changelog, bump, counts, set_version, VERSION_PY  # noqa: E402

REGION = "TWMS"
LOG = ROOT / ".cache" / "daily_mio.log"
TASK = "PrisonDiary 每日補紙娃娃"
CATALOG = WEB / "avatar-mio" / "catalog.json"
# 這支會改、會提交的檔案；開始前這些要是乾淨的
PATHS = ["web/avatar.json", "web/avatar", "web/avatar-mio", "web/avatar-effects.json", "web/index.html", "src/mapleexp/__init__.py"]
DATA_PATHS = PATHS[:4]
# 排程裡沒有人能按 Git Credential Manager 的視窗：推送改用 gh 的登入，也不准 git 開口問
GIT_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "credential.helper", "GIT_CONFIG_VALUE_0": "",
    "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": "!gh auth git-credential",
}


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


# 排程用 pythonw 跑，叫 git、python 時別每次閃一個黑色視窗
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def env() -> dict:
    return {**os.environ, "PYTHONUTF8": "1", **GIT_ENV}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, encoding="utf-8", env=env(),
                          creationflags=NO_WINDOW).stdout.strip()


def run(*args: str) -> int:
    """跑一支腳本，輸出接在 log 後面。"""
    with LOG.open("a", encoding="utf-8") as f:
        return subprocess.run([sys.executable, *args], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, env=env(),
                              creationflags=NO_WINDOW).returncode


def safe_to_commit() -> str | None:
    """不能自動提交的原因；可以的話回 None。"""
    if git("branch", "--show-current") != "main":
        return "目前不在 main"
    git("fetch", "--quiet", "origin", "main")
    if git("rev-parse", "HEAD") != git("rev-parse", "origin/main"):
        return "本機的 main 跟 GitHub 不同步"
    dirty = git("status", "--porcelain", "--", *PATHS)
    if dirty:
        return "紙娃娃資料、版號或更新公告有還沒提交的修改：" + " ".join(line[3:] for line in dirty.splitlines()[:5])
    return None


def latest_version() -> str:
    request = urllib.request.Request(f"{API}/wz", headers={"User-Agent": "PrisonDiary-daily (https://github.com/andy971029/PrisonDiary)"})
    with urllib.request.urlopen(request, timeout=60) as res:
        versions = json.loads(res.read())
    ready = [int(v["mapleVersionId"]) for v in versions
             if v.get("region") == REGION and v.get("isReady") and v.get("hasImages") and str(v.get("mapleVersionId")).isdigit()]
    if not ready:
        raise ValueError(f"io 沒有可以用的 {REGION} 版本")
    return str(max(ready))


def current_version() -> str:
    source = json.loads(CATALOG.read_text(encoding="utf-8")).get("source", "")
    return source.rsplit(" ", 1)[-1]


def seed(old: str, new: str) -> int:
    """新版本的資料夾先放舊版本抓過的檔案（硬連結，連不了就複製），只有新出的要抓。回傳放了幾個。"""
    src, dst = cache_dir(REGION, old), cache_dir(REGION, new)
    dst.mkdir(parents=True, exist_ok=True)
    n = 0
    for path in src.iterdir():
        if path.name.startswith("_") or not (path.name.endswith(".json.gz") or path.name.endswith(".missing")):
            continue
        target = dst / path.name
        if target.exists():
            continue
        try:
            os.link(path, target)
        except OSError:
            shutil.copy2(path, target)
        n += 1
    return n


def fetched(version: str) -> set[str]:
    folder = cache_dir(REGION, version)
    return {p.name for p in folder.glob("*.json.gz") if not p.name.startswith("_")} if folder.exists() else set()


def restore() -> None:
    """轉檔或測試失敗：紙娃娃資料退回提交時的樣子（開始前確認過是乾淨的，多出來的檔案都是這次產生的）。"""
    git("restore", "--", *DATA_PATHS)
    git("clean", "-fdq", "--", *DATA_PATHS)


def daily(dry_run: bool) -> int:
    reason = None if dry_run else safe_to_commit()
    if reason:
        log(f"跳過：{reason}")
        return 0
    old, new = current_version(), latest_version()
    log(f"io {REGION} 最新 {new}，紙娃娃目前用 {old}")
    if dry_run:
        return 0
    if new != old:
        log(f"版本換了：先把 {old} 抓過的 {seed(old, new)} 個檔案放進 {new}")
    before_files = fetched(new)
    code = run(str(ROOT / "scripts" / "fetch_avatar_mio.py"), "--region", REGION, "--version", new)
    added = len(fetched(new) - before_files)
    log(f"抓到 {added} 件新的" + ("（有些失敗，見 failed.json，明天再試）" if code == 2 else ""))
    if code not in (0, 2):
        log("抓資料失敗，結束")
        return 1
    if not added:
        return 0

    before = counts(WEB)
    if run(str(ROOT / "scripts" / "import_avatar_mio.py"), "--region", REGION, "--version", new):
        log("轉檔失敗，紙娃娃資料還原，沒有發布")
        restore()
        return 1
    after = counts(WEB)
    gained = {k: after[k] - before.get(k, 0) for k in ("時裝", "髮型", "臉型") if after[k] != before.get(k, 0)}
    if not git("status", "--porcelain", "--", *DATA_PATHS):
        log("轉完紙娃娃沒有變化，不用發布")
        return 0
    if run("-m", "unittest", "discover", "-s", "tests", "-t", "tests"):
        log("測試沒過，紙娃娃資料還原，沒有發布")
        restore()
        return 1

    old_ver = git("show", f"HEAD:{VERSION_PY.relative_to(ROOT).as_posix()}").split('__version__ = "', 1)[1].split('"', 1)[0]
    ver = bump(old_ver)
    set_version(old_ver, ver)
    what = "、".join(f"{k} {v:+d}" for k, v in gained.items()) or "資料"
    note = f"紙娃娃從台版資料補上新出的時裝、髮型和臉型（{what}）。" if gained else "紙娃娃的台版補充資料更新了。"
    add_changelog(ver, [note])
    if run(str(ROOT / "scripts" / "publish_avatar.py")):
        log("推紙娃娃的 repo 失敗，沒有提交；資料留在工作目錄")
        return 1
    git("add", "-A", "--", *PATHS)
    body = f"maplestory.io {REGION} {new}：{what}\n\n每日排程（scripts/daily_mio.py）自動發布。"
    git("commit", "-q", "-m", f"Data: add new dress-up items from maplestory.io (v{ver})\n\n{body}")
    git("push", "-q", "origin", "main")
    log(f"已發布 v{ver}：{what}")
    return 0


def install() -> int:
    """登記 Windows 工作排程器：每天 16:00，用這個 Python 跑這支；錯過了（電腦沒開）開機後補跑。"""
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    exe = pyw if pyw.exists() else py           # pythonw 不會跳出黑色視窗
    script = (
        f"$a = New-ScheduledTaskAction -Execute '{exe}' -Argument '\"{Path(__file__).resolve()}\"' -WorkingDirectory '{ROOT}';"
        "$t = New-ScheduledTaskTrigger -Daily -At 16:00;"
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew;"
        f"Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Settings $s -Force | Out-Null;"
        f"(Get-ScheduledTask -TaskName '{TASK}' | Get-ScheduledTaskInfo).NextRunTime"
    )
    result = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True)
    print(result.stdout.strip() or result.stderr.strip())
    return result.returncode


def uninstall() -> int:
    script = f"Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false"
    return subprocess.run(["powershell", "-NoProfile", "-Command", script]).returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--install", action="store_true", help="登記每天 16:00 的排程")
    parser.add_argument("--uninstall", action="store_true", help="拿掉排程")
    parser.add_argument("--dry-run", action="store_true", help="只看版本，不抓、不改檔案")
    args = parser.parse_args()
    if args.install:
        return install()
    if args.uninstall:
        return uninstall()
    try:
        return daily(args.dry_run)
    except Exception as err:  # noqa: BLE001 - 排程裡沒人看得到例外，記進 log
        log(f"出錯：{err!r}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
