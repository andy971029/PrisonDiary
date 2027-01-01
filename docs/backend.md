# 後端服務規格（`server/`）

## 執行環境與架構原則

- **單檔零依賴**：`server/app.py` 僅使用 Python 3.11+ 標準函式庫（`ThreadingHTTPServer` + `sqlite3`），後台 HTML 內嵌在 `ADMIN_PAGE`。
- **資源限制**：部署於低記憶體主機（Raspberry Pi 3，systemd `MemoryMax=96M`），SQLite 啟用 WAL 模式與 `synchronous=NORMAL` 降低 SD 卡寫入，正常請求不寫 log（只記錄 400+）。
- **合法名稱表**：`server/names.json`（由 `scripts/export_server_names.py` 產生）必須與 `server/app.py` 一起部署；服務每次啟動皆依目前清單重算全部紀錄的 `status`。

## 核心組件與資料規則

- **`Store`（SQLite）**：`records`（主鍵 `uid`，無公開刪除）、`looks`、`glyphs`、`snapshots`、`reports`、`report_messages`、`notices`。排行榜結果快取 60 秒，寫入即失效。
- **入榜條件（`status == ""`）**：活躍滿 10 分鐘、有角色名與等級、職業與地圖皆在 `names.json` 合法清單內，且非女神組隊任務地圖。不符者照常留存並於 `status` 記原因供查核。
- **隱私隔離**：`uid`、IP、`owner`（瀏覽器金鑰雜湊）絕不出現於任何公開回應；IP 僅於本機通道轉發時信任 `CF-Connecting-IP`／`X-Forwarded-For`。
- **`ZakumRooms`（純記憶體）**：炎魔第一階段 4 碼組隊房間，重啟清空、15 分鐘未同步離線。
- **官網活動抓取（`GET /api/events`）**：背景執行緒每日台灣時間 16:00 後抓官網 `navbarData.js` 追最新機率頁（最多 7 次請求），快取於記憶體供紙娃娃當期活動篩選。

## API 端點速查

| 類別 | 端點 |
| --- | --- |
| 練功與排行 | `POST /api/records`、`POST /api/records/rename`、`GET /api/leaderboard`、`GET /api/training`、`GET /api/runway` |
| 紙娃娃造型 | `POST /api/looks`、`POST /api/looks/mine` |
| 炎魔組隊 | `POST /api/zakum/sync`、`POST /api/zakum/join`、`POST /api/zakum/leave`、`POST /api/zakum/reset` |
| 回報與診斷 | `POST /api/glyphs`、`POST /api/snapshots`、`POST /api/reports`、`POST /api/reports/{mine,thread,reply,file}` |
| 公告與活動 | `GET /api/notices`、`GET /api/events`、`GET /api/health` |
| 舊版相容 | `POST /api/records/delete`、`DELETE /api/records/<uid>`（固定回 `204` 不刪，避免舊網頁卡重試） |
| 管理後台（需登入） | `/admin`、`/admin/api/{notices,unread,reports}` |

## 自動部署（`server/autodeploy.py`）

- systemd timer（`prisondiary-autodeploy.timer`）每 5 分鐘查詢 `main` 最近一次 **CI 通過**的 commit。
- 僅當 `server/app.py`、`server/names.json` 或 `server/autodeploy.py` 有變動時執行：語法與 smoke 測試 → 備份舊版與資料庫（保留最新 5 份）→ 換檔重啟 `prisondiary-api` → 驗證 `/api/health`；任一步失敗自動回滾並通知。
- **跨前後端相容性**：若前端新功能依賴新後端 API，須先推僅改後端的 commit，待自動部署完成（或手動更新後端）再推前端；前端應能容忍舊後端數分鐘的過渡期。
- 本機 SSH 位址與手動部署指令見 gitignored 的 `AGENTS.local.md`。
