# 時裝紙娃娃子系統規格

## 資料來源與優先順序

紙娃娃採兩層資料，載入時「**後者覆蓋前者**」：`index["packs"] = [wz-*..., 經典版客戶端包...]`，也就是**經典版客戶端 > 正服 WZ**。

1. **經典版客戶端基準（31 包，117.7 MB）**：由 `scripts/export_avatar.py` 與 `scripts/export_avatar_effects.py` 從經典版匯出（2,387 件時裝、494 款髮型、312 款臉型、56 件特效、背景 `back*.webp`、武器攻擊與姿勢表 `attacks`/`stances`）。2026-12-17 客戶端加密後保留此快照作為基準，不可覆寫遺失。
2. **正服 WZ 補充層（100 包 `wz-*.bin`，V284）**：由 `scripts/import_avatar_wz.py` 透過 `src/mapleexp/wz.py` 直接讀取本機安裝的正服《新楓之谷》（64 位元分包 `PKG1` WZ）：
   - `Data/String/String_000.wz` → `Eqp.img`（道具／髮型／臉型中文名稱）。
   - `Data/Effect/Effect_000.wz` + `_Canvas` → `ItemEff.img`（官方特效影格與精準 `pos`／`z` 定位，共併出 1,610 件寫入 `web/avatar-effects.json`）。
   - `Data/Character/{Face,Hair,Accessory,Cap,Cape,Coat,Glove,Longcoat,Pants,Shield,Shoes,Weapon}/`。

## 關鍵不變量與規則

- **編號段**：
  - 臉型：`avatar.is_face()` → `20–29xxx`、`50–59xxx`、`80–89xxx`；`default` 空著時自動改取 `blink[0]`（睜眼）。
  - 髮型：`avatar.is_hair()` → `30–49xxx`、`60–79xxx`。
  - 現金裝備：僅收 `info/cash` 為真且前綴在 `avatar.CATEGORIES` 內的項目；時裝武器（`170xxxx`）僅保留經典版 17 種武器類型（`avatar.WEAPON_TYPES`），保留 `exceptLinkCashWeaponData` 與連結表借圖規則。
  - 性別判斷（`web/index.html` 的 `DOLL_STYLE_SEX`）：時裝看千位數（0 男、1 女）；髮型／臉型依千位數表判斷（含 `65–71xxx` 髮型、`57–58xxx`／`80–81xxx` 臉型）。
- **圖層排序**：`src/mapleexp/avatar.ORDER` 已併入正服 `Base/zmap.img` 新增的 24 層，並輸出到 `web/avatar.json` 的 `order`。
- **同名去重（`dollDuplicates`）**：同分類、同名、同性別只列一件，依序優先：有圖 > 不限性別 > 經典版客戶端（非 `wz-` 包）> 編號最小。隱藏的項目仍留目錄中，舊存檔／儲存格／排行榜照常畫得出來。
- **壓縮與分包上限**：
  - 單件圖集先做相同 RGBA 像素無損去重；無損 WebP `<= 64 KB` 維持 100% 無損，超過 64 KB（大片光影特效）改比對 `WebP quality=92 + alpha_quality=100` 取較小者。
  - `pack_key()` 將臉型（/5000）、髮型（/2000）、帽子／鞋子（/1000）、套服／披風（/500）、武器（/50）細切，確保每包 `.bin` 遠小於 GitHub 50 MB 警告線（目前最大 30.05 MB）。
  - 圖示與縮圖保留完整 PNG（`web/avatar/*.png`，不發布）供可逆合併用，同時切成每 448 格一段的 `.webp` 供網頁 `IntersectionObserver` 延遲載入。
- **GitHub Pages 1 GB 容量紅線**：`PrisonDiary-avatar` 總發布容量（`web/avatar.json` + `web/avatar/` 非 PNG 檔，目前 **875.31 MB**）必須維持在 1 GB 以下。`publish_avatar.py` 預設會多留上一版 `.bin` 給 CDN 10 分鐘快取；若一次更換大量包導致「舊包＋新包」接近 1 GB，發布時請加 `--clean`。

## 正服改版更新流程

```powershell
# 1. 先透過 beanfun! 把本機正服更新到最新版
# 2. 自動偵測正服版本與雜湊、轉檔並可逆合併進 web/avatar.json 與 web/avatar-effects.json
.\.venv313\Scripts\python.exe scripts\import_avatar_wz.py

# 3. 檢查容量（總發布 < 1 GB、單包 < 50 MB）並跑測試、升版號、提交後發布：
.\.venv313\Scripts\python.exe scripts\publish_avatar.py          # 日常更新（保留上一版包）
.\.venv313\Scripts\python.exe scripts\publish_avatar.py --clean  # 僅在大量換包逼近 1 GB 時使用
```

`web/avatar-wz/merged.json` 記錄合併前的格數與 `avatar.json` SHA1，因此 `--merge-only` 與重複執行 `import_avatar_wz.py` 皆具冪等性（先退回再重併）。
