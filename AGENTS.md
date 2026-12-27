# PrisonDiary（服刑日誌）— AI 協作與專案總覽

楓之谷：經典版網頁練功助手（https://andy971029.github.io/PrisonDiary/）。
前端整個介面寫在單檔 `web/index.html`（約 8,500 行），畫面辨識與追蹤是 Python（`src/mapleexp/`）透過 Pyodide 在瀏覽器內執行；排行榜、診斷回報、炎魔組隊與官網活動由純標準函式庫後端 `server/app.py` 跑在 Raspberry Pi 上；紙娃娃大型資源包獨立發布到 `PrisonDiary-avatar` repo 的 GitHub Pages。

## 語言與溝通

- 回覆使用者、程式註解、文件、`README.md` 與 commit 內文一律用**繁體中文**。
- commit 標題用**英文**（`vX.Y.Z: <摘要>` 或 `<區塊>: <摘要> (vX.Y.Z)`）。
- 需求明確時一次做到底：實作 → 測試 → 瀏覽器實機確認 → 提交 → 發布／推送 → 盯完部署綠燈，最後簡明回報。

## Token 節約與按需閱讀規則（重要）

**不要一進來就整份讀取 `README.md`（>80 KB）或 `web/index.html`（~8,500 行）。**
依任務只讀對應的小型模組文件，需要修改 `web/index.html` 時先用 `docs/architecture.md` 的函式前綴搜行號再局部讀取：

| 任務領域 | 先讀這份（約 1–3 KB） | 關鍵程式碼位置 |
| --- | --- | --- |
| 系統架構、`index.html` 區塊導覽 | `docs/architecture.md` | `web/index.html`、`web/bridge.py` |
| 為什麼這樣設計／已驗證過的死路 | `docs/decisions.md` | 改架構或重構前必看，避免重踩雷 |
| 時裝紙娃娃、正服 WZ、分包發布 | `docs/avatar.md` | `src/mapleexp/avatar.py`、`wz.py`、`scripts/import_avatar_wz.py`、`publish_avatar.py` |
| 經驗／楓幣／祈禱／縮放／OCR 辨識 | `docs/vision.md` | `src/mapleexp/vision/`、`src/mapleexp/core/` |
| 排行榜、回報、後台、炎魔組隊、Pi 後端 | `docs/backend.md` | `server/app.py`、`server/autodeploy.py`、`server/names.json` |
| 完整對外說明（僅同步文件時局部讀寫） | `README.md` | 改動對外功能／API／資料表時同步更新 |
| 本機私有環境（SSH、個人路徑、樣本） | `AGENTS.local.md`（gitignored） | 若本機存在才讀，內容不可寫入進 Git 的檔案 |

## 常用指令

```powershell
# 跑全部單元測試（系統 Python 沒有 numpy，必須用 .venv313 或 .venv；耗時約 1–3 分鐘）
.\.venv313\Scripts\python.exe -m unittest discover -s tests -t tests

# 跑單一測試模組（tests/ 不是套件，須切進 tests/ 執行，由 helpers.py 掛載 src/）
Set-Location tests; ..\.venv313\Scripts\python.exe -m unittest test_avatar test_wz test_changelog

# 打包瀏覽器端 Pyodide 套件（web/mapleexp.zip，gitignored）
.\.venv313\Scripts\python.exe scripts\build_web.py

# 本機開網頁（會自動打包 mapleexp.zip，開啟 http://localhost:8765/）
.\web\serve.cmd

# 本機試跑後端（網頁在 localhost 開啟時網址加 ?api=http://127.0.0.1:8899 即可指向）
.\.venv313\Scripts\python.exe server\app.py --port 8899 --db <暫存.db>
```

## 發版強制清單（同一個 commit 完成）

只要有使用者可見的功能、介面或資料更新（發版）：
1. **同步改兩處版號**：`src/mapleexp/__init__.py`（`__version__`）與 `web/index.html`（`#app-version`）。
2. **新增更新公告**：在 `web/index.html` 的 `<script type="application/json" id="changelog">` 最上方新增一筆 JSON（`v` 必須與版號一致，由 `tests/test_changelog.py` 自動把關；`notes` 用玩家看得懂的白話短句，不寫程式細節或函式名稱）。
3. **同步文件**：功能、API、資料表或架構變動時同步更新 `README.md` 與對應 `docs/*.md`。
4. **若紙娃娃資料有變**：先在本地確認 `PrisonDiary-avatar` 總發布容量 < 1 GB（單 `.bin` < 50 MB），提交主 repo 後執行 `scripts/publish_avatar.py`，再推主站 `main`。
5. **瀏覽器實機確認**：可用本機 headless Chrome（`--headless=new --remote-debugging-port=...`）加 Node CDP 腳本截圖與檢查 Console 錯誤，測完務必關閉伺服器與 Chrome。

## 介面設計偏好（使用者明定）

- 標題下方不放解釋性副標題，需要說明時改用 `title` 提示（後台亦同）。
- 載入中統一使用覆蓋整塊區域的遮罩（沿用 `.rank-mask`／`.doll-mask`），不只顯示單行文字。
- 各分頁須撐滿視窗、不出現外層捲軸，內容在卡片內部捲動（新分頁要加入 fit-to-window CSS）。
- 對話框沿用 `<dialog class="settings">` 與既有按鈕樣式（`.go`、`.secondary`）。

## 環境與工具硬限制

- **CI 沒有 Pillow**：`.github/workflows/pages.yml` 只裝 `requirements.txt`（`numpy`、`lz4`）。凡是進 `tests/` 的測試不可強依賴 `PIL` 或 `texture2ddecoder`。
- **不能推送 `.github/workflows/*`**：目前 token 無 `workflow` 權限；新靜態資源請內嵌或放進 workflow 既有複製目錄。
- **換行與編碼**：`core.autocrlf=true`，`server/**` 維持 `eol=lf`（Linux 執行），`web/serve.cmd` 限純 ASCII。用檔案編輯工具改碼避免殼層吞掉反斜線。
- **Windows Python 環境**：匯出圖片需要 `UnityPy`、`Pillow`、`lz4`，須用 python.org 官方簽章的 `.venv313`（不可用 `uv`，會被 Windows Smart App Control 攔截）。
- **勿手改生成物**：`web/*.json`（除 `web/jobguide.md`）、`web/avatar/*`、`server/names.json` 皆由 `scripts/` 產出。

## 跨 Session／跨 LLM 交接習慣

切換 LLM 或開啟長任務的新 session 前，可請上一個 session 輸出 15–25 行交接摘要（目前進度／剛改的檔案／未解問題／下一步），新 session 只需讀取 `AGENTS.md` + 對應 `docs/<模組>.md` + 該摘要即可無縫接手。
