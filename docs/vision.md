# 畫面辨識與練功追蹤子系統規格

所有辨識邏輯位於 `src/mapleexp/vision/`，追蹤狀態機與統計位於 `src/mapleexp/core/`，由 `web/bridge.py` 在 Pyodide 裡串接前端 `getDisplayMedia` 畫面。

## 各項目辨識策略

| 項目 | 模組 | 策略與關鍵不變量 |
| --- | --- | --- |
| 經驗值（絕對值＋百分比） | `vision/reader.py`、`core/reading.py` | 內建點陣模板比對（不用 OCR）；`repair_unresolved` 利用「兩位小數」規則補齊 2×2 小數點，僅缺百分比仍採絕對值 |
| 整張等比放大 | `vision/scaling.py` | 經驗欄找不到時每 5 秒從非黑框猜原生解析度（1366×768 等），最近鄰縮回；前端 `drawImage` 關平滑同步取樣 |
| 非整數介面放大（如 ×1.25） | `vision/uiscale.py` | 量狀態列頂端亮線（原生 1363px）算倍率；經驗值在原圖比展開模板，祈禱／加倍券找取樣起點還原，楓幣／等級在原圖切字 |
| 神聖祈禱倒數 | `vision/prayer.py`、`core/prayer.py` | 掃右上第一排 buff（視窗模式退避擴大搜尋），每列正規化抗灰化，白字表 `1m+`、黃字讀秒數並用 5 格中 3 格算出同結束時刻防誤讀；短暫遮擋倒數不中斷 |
| 經驗加倍券（1.5x／2x） | `vision/expcoupon.py`、`core/expcoupon.py` | 只在 buff 列比對共同基底＋右上倍率字樣，避開背包內同圖示；連續遮擋 < 3 格或 8 秒不中斷 |
| 楓幣 | `vision/meso.py`、`core/meso.py` | 認背包底部「楓幣框＋楓葉點數框」上下白框自動追蹤；未知數字字形交 OCR 讀對後學習並透過 `/api/glyphs` 回報 |
| 角色／職業／等級／地圖 | `vision/identity.py`、`vision/ocr.py`、`core/mapvocab.py`、`core/jobvocab.py` | Tesseract.js（`chi_tra` + 英文等級）；等級只升不降、名牌連 3 次同新名才換角（或經選角畫面）、換地圖需在 2 傳送點／回村內或連看 60 秒才換 |

## 紀錄、診斷與修正機制

- **歷史紀錄**：依「角色 × 地圖」分段，活躍未滿 10 分鐘丟棄不存不傳；存於 `localStorage` 並自動同步後端。
- **角色名墨跡修正**：辨識常錯字時由使用者手動修正，記下名牌墨跡（`mapleexp.namefix.v1`，最多 20 筆），像素差 < 12% 直接套用新名並呼叫 `POST /api/records/rename`。
- **診斷快照**：每段首尾與異常超 15 秒自動上傳小裁切圖（<20 KB，不傳整張畫面）至 `POST /api/snapshots`；主動回報才傳凍結整張 JPEG。
- **測試注意事項**：修改祈禱或縮放辨識前，請先執行 `tests/test_prayer.py`、`tests/test_uiscale.py`、`tests/test_scaling.py`、`tests/test_vision.py`；若本機有 `.claude/samples/` 實機樣本可一併驗證。
