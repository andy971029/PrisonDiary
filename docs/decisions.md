# 架構決策紀錄（ADR）與已驗證的死路

這份文件記錄關鍵設計**為什麼這樣決定**以及**試過但放棄的方案**，避免新 session 重複踩坑或好心改壞。

## ADR-001：數值辨識不用 OCR，改用內建字元模板（2026-11）
- **決策**：經驗值、神聖祈禱倒數、楓幣數字、經驗加倍券皆用像素模板比對；Tesseract.js 只用於中文角色名／職業／地圖與英文等級數字，且搭配合法名單與投票防誤判。
- **原因**：實測 OCR 讀遊戲點陣數字幾乎全錯（尤其小數點 2×2 像素、倒數數字沾黏、buff 圖示灰化）。
- **延伸**：楓幣／等級遇未知字形才交 OCR 學習並透過 `POST /api/glyphs` 回報整理進內建模板。

## ADR-002：前端單檔 `web/index.html` + Pyodide 打包 `src/mapleexp`（2026-11）
- **決策**：不導入 Node 建置框架，介面全寫在 `web/index.html`，辨識引擎直接複用桌面版 Python 程式碼，以 `scripts/build_web.py` 打包成 `web/mapleexp.zip` 在瀏覽器 Pyodide 執行。
- **原因**：零安裝、零前端建置依賴、演算法與單元測試可完全在本地 Python 驗證；只看瀏覽器分享畫面，不接觸遊戲程序。

## ADR-003：整張縮放（`scaling.py`）與介面非整數放大（`uiscale.py`）分開處理（2026-12）
- **決策**：視窗比遊戲解析度大時用最近鄰等比縮回（`scaling.py`）；遊戲解析度設得比視窗大導致字體／圖示各自非整數放大（如 ×1.25）時改由 `uiscale.py` 量狀態列亮線算倍率，並在原尺寸展開模板比對。
- **原因**：非整數縮放每個字重複的像素欄不同，整張縮回必然把幾個字縮壞；分開處理才能同時支援兩種環境。

## ADR-004：圖鑑小圖打包與紙娃娃拆獨立 repo `PrisonDiary-avatar`（2026-12）
- **決策**：CI 用 `scripts/pack_images.py` 將怪物／NPC／小地圖併成十餘個 `.bin`；紙娃娃資料不進主站 Pages，改由 `scripts/publish_avatar.py` 無歷史 force-push 到 `PrisonDiary-avatar`（同 GitHub Pages 網域、免 CORS），瀏覽器用 HTTP Range 抓單件。
- **原因**：GitHub Pages 檔案一多就會卡死在 `syncing_files`，且整站受 1 GB 軟上限約束。
- **注意**：`publish_avatar.py` 預設保留上一版 `.bin` 應對 Pages 10 分鐘快取；整批切換分包結構時加 `--clean` 避免新舊疊加破 1 GB。

## ADR-005：2026-12-17 經典版 bundle 加密後的雙軌資料策略（2026-12）
- **背景**：2026-12-17 改版後，經典版客戶端 `.bundle` 全數改由 `GUPS.AddressableShield` 加密（不再是 `UnityFS`），`scripts/export_*.py` 目前讀不到新經典版資源，且**禁止逆向或繞過加密**。
- **決策**：
  - **紙娃娃時裝／髮型／臉型**：改讀本機安裝的官方正服《新楓之谷》標準 64 位元分包 WZ（見 ADR-006）。
  - **經典版舊地圖（如殘暴炎魔）**：保留手動腳本 `scripts/import_maps_mio.py`（GMS v83 結構 + TWMS 256 地名），因正服已歷經 Big Bang 地圖改版，無法替代經典版舊地圖。

## ADR-006：紙娃娃徹底淘汰 maplestory.io，改走「經典版客戶端 + 正服 V284 WZ」（2026-12-27）
- **決策**：移除 `avatar_mio.py`、`fetch_avatar_mio.py`、`import_avatar_mio.py`、`daily_mio.py`（及 Windows 每日排程）、`web/avatar-mio/` 與 `mio-*.bin`，全面改由 `src/mapleexp/wz.py` + `scripts/import_avatar_wz.py` 直接讀取本機正服 WZ。
- **原因**：
  1. maplestory.io 台版停在 V256（落後正服 28 個改版，缺蘿米全套等新外觀）且有 429 限速與抓檔失敗。
  2. 實測比對 `web/avatar-mio/catalog.json` 全部 24,903 筆：正服 V284 涵蓋 **100% 現金時裝（7,202/7,202）**與所有非空圖髮型／臉型（正服沒有的 25 髮型、55 臉型原本全為 `blank` 空圖），是嚴格超集合、零真圖損失。
  3. 正服 `Effect/ItemEff.img` 直接提供官方 `pos` 與 `z` 圖層，讓原本 592 件靠規則猜測的特效全部升級為官方精準定位（總計 1,610 件），且清零全部 268 件 `blank` 替代底圖。

## ADR-007：大特效圖集壓縮門檻（64 KB）與大 `.img` 共享 `mmap` 解析（2026-12-27）
- **決策**：
  - 圖集編碼採「相同像素無損去重」；單件無損 WebP `<= 64 KB` 維持 100% 無損（涵蓋 95.3%、35,120 件一般像素圖），僅 `> 64 KB`（1,728 件現代大片光影武器／披風特效）改比對 `WebP quality=92 + alpha_quality=100`（無損透明通道）取較小者。
  - 超過 4 MB 的 WZ `.img`（如 246.8 MB 的 `Effect/_Canvas/ItemEff.img`）在 `WzCanvasStore` 中改用作業系統共享 `mmap` + `index_img_top()` 頂層位移表按需解析單一道具。
- **原因**：全無損打包總發布量達 977 MB 逼近 1 GB 上限，壓縮 >64 KB 特效圖後降至 **875.31 MB**（單包最大 30.05 MB）且無感損耗；若 15 個 worker 各自完整載入 246.8 MB `ItemEff.img` 會耗掉 >8 GB 記憶體並反覆 LRU 驅逐重解。

## ADR-008：排行榜無登入設計與 Raspberry Pi 單檔後端（2026-11–12）
- **決策**：無帳號登入；瀏覽器自生金鑰，後端僅存雜湊（`owner`）做角色造型／改名／回報歸屬驗證，紀錄以內容指紋 `uid` 冪等去重；後端 `server/app.py` 零第三方套件、SQLite WAL + `synchronous=NORMAL`、記憶體上限 `96M`。
- **原因**：Pi 3 僅 1 GB RAM + 8 GB SD 卡，降低寫入頻率與記憶體佔用；免帳號大幅降低玩家使用門檻。

## ADR-009：Windows 用官方簽章 `.venv313`；CI 測試不依賴 Pillow（2026-12）
- **決策**：匯出圖片的 `.venv313` 必須用 python.org 安裝器建立（不可用 `uv`）；核心模組（如 `wz.decode_canvas_rgba`）只依賴 `numpy`，`PIL` 僅於腳本層按需匯入。
- **原因**：Windows Smart App Control 會攔截 `uv` 無簽章的 `python.exe`；GitHub Actions CI 只安裝 `requirements.txt`（`numpy`、`lz4`），未安裝 Pillow。

## ADR-010：以單元測試取代口頭規則，禁止改動 workflow 檔（2026-12）
- **決策**：版號同步、公告格式（`test_changelog.py`）、`server/names.json` 一致性（`test_server.py`）全部寫成自動測試由 CI 把關；不改 `.github/workflows/*`（token 缺 `workflow` 權限無法推送）。
