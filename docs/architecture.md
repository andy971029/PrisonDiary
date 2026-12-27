# 系統架構與檔案導覽

## 整體拓撲

```
瀏覽器（GitHub Pages: andy971029.github.io/PrisonDiary/）
 ├── web/index.html          整個單頁介面（HTML + CSS + JS，約 8,500 行）
 ├── web/bridge.py + mapleexp.zip（Pyodide 載入 src/mapleexp/ 辨識與追蹤）
 ├── web/*.json + packs/     圖鑑資料快照（CI 由 pack_images.py 打包小圖）
 ├── ──▶ GitHub Pages: PrisonDiary-avatar（同網域，Range 讀取 avatar.json 與 *.bin）
 └── ──▶ HTTPS Tailscale Funnel ──▶ Raspberry Pi server/app.py（SQLite + 記憶體房間）
```

## 目錄職責速查

- `src/mapleexp/`：核心 Python 套件（會被 `scripts/build_web.py` 打包進 `web/mapleexp.zip`）
  - `vision/`：畫面定位、縮放（`scaling.py`、`uiscale.py`）、二值化切割、字元模板比對（`reader.py`、`templates.py`、`prayer.py`、`expcoupon.py`、`meso.py`、`identity.py`、`panels.py`）。
  - `core/`：追蹤狀態機與統計（`tracker.py`、`reading.py`、`stats.py`、`exptable.py`、`prayer.py`、`expcoupon.py`、`meso.py`、`jobvocab.py`、`mapvocab.py`）。
  - 資料轉換器：`gamedata.py`（舊版未加密 UnityFS）、`wzjs.py`、`spritesheet.py`、`wz.py`（正服 64 位元分包 WZ）、`avatar.py`、`monsterbook.py`、`itembook.py`、`worldbook.py`、`worldmap.py`、`skillbook.py`、`lz4py.py`。
  - `win32/capture.py`：瀏覽器用型別替身（真正截圖走前端 `getDisplayMedia`）。
- `scripts/`：本機資料匯出、轉檔與部署腳本（不進瀏覽器）
  - 經典版圖鑑匯出（12/17 加密後暫不可直讀）：`export_mapvocab.py`、`export_monsterbook.py`、`export_itembook.py`、`export_worldbook.py`、`export_worldmap.py`、`export_avatar.py`、`export_avatar_effects.py`、`export_skillbook.py`、`export_server_names.py`、`update_data.py`。
  - 補充資料匯入：`import_avatar_wz.py`（正服 WZ 紙娃娃）、`import_maps_mio.py`（炎魔舊地圖）。
  - 建置與發布：`build_web.py`、`pack_images.py`、`publish_avatar.py`、`serve_web.py`。
- `server/`：`app.py`（API 與內嵌管理後台）、`names.json`（合法職業／地圖清單）、`autodeploy.py`（Pi 自動部署）、systemd unit 檔。
- `tests/`：全部單元測試（非 Python 套件，透過 `tests/helpers.py` 掛入 `src/`）。

## `web/index.html` 快速定位索引

修改 `web/index.html` 時**不要整份讀取**，請依下列錨點搜尋關鍵字／函式前綴後局部讀取：

| 區段 | 約略行號（v0.68.0） | 搜尋錨點／函式前綴 |
| --- | --- | --- |
| CSS 樣式（含深淺主題、fit-to-window） | L26–L1385 | `:root`、`.doll-`、`.rank-`、`.zk-` |
| 主頁結構（練功助手、小工具、頁籤） | L1386–L1575 | `id="app-version"`、`<section>` |
| 排行榜（個人／練功／伸展台）HTML | L1577–L1640 | `#rank-people`、`#rank-train`、`#rank-runway` |
| 圖鑑與職業 HTML | L1642–L1783 | `#allbook`、`#bestiary`、`#questbook`、`#mapbook` |
| 紙娃娃 HTML | L1785–L1815 | `.doll-shop`、`.doll-stage` |
| 對話框與更新公告 JSON | L1817–L1993 | `#settings-dlg`、`#report-dlg`、`#doll-palette`、`#changelog` |
| 練功主迴圈、Pyodide、紀錄與診斷快照 | L1994–L3900 | `syncButtons`、`syncKey`、`snapState`、`SYNC_API` |
| 小浮窗（PiP）與女神組隊小工具 | L3907–L4345 | `syncMini`、`goddessBody` |
| 炎魔前置第一階段小工具與組隊同步 | L4347–L4650 | `ZK_MAPS`、`zkSave`、`zkFeed`、`zkSync` |
| 圖鑑搜尋、展開、地圖小卡與世界地圖 | L4770–L6090 | `bookFilter`、`bookDetail`、`CLASSIC_OPEN` |
| 紙娃娃引擎、去重、特效、活動篩選、調色盤 | L6093–L7225 | `DOLL_BASE`、`dollIndex`、`dollDuplicates`、`dollCompose`、`DOLL_STYLE_SEX`、`dollEvMatch` |
| 排行榜與名模伸展台渲染 | L7231–L7740 | `rankBoost`、`rankPortrait`、`rankPick` |
| 職業分支、技能與攻略渲染 | L7742–L8145 | `jobSave`、`jobPick` |
| 設定表單與初始化收尾 | L8150–L8468 | `syncSettingsForm` |
