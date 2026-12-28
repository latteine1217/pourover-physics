# V60 本機單杯模擬與粒徑分析狀態

目前版本以 [Kinu 29 4:12 影片校準基準](docs/experiment_log.md#baseline-current) 為參考案例，整合單杯 V60 本機沖煮模擬、CSV 粒徑分析與離線照片粒徑分析。

啟動方式：於專案根目錄執行 `uv run python -m pour_over.web`，開啟 `http://127.0.0.1:8765/`（僅限本機連線，無跨請求狀態留存）。

## 目前狀態

- **沖煮模擬（[pour_over/web.py](pour_over/web.py)、[pour_over/web_assets/](pour_over/web_assets/)）**：
  - 預設載入 `GET /baseline` 重播 Kinu 29 4:12 影片逐秒注水與校準狀態；編輯水溫、注水段落或選填的「移開濾杯 (s)」後切換至分段等速模擬（`POST /simulate`）。未移開時以 180 s 讀值；填寫移開時間（`remove_at`，1–180 s 且不早於最後注水結束）時模擬止於移開時刻並在該時刻讀杯量、杯溫、TDS 與萃取率，杯中溶質依杯量對應床層累積出液計算，移開時仍在濾杯內的水以「濾杯殘留」顯示。含讀值時間、有效杯門檻、停流判定與 TDS 分母說明。
- **粒徑分析 — CSV 匯入（[pour_over/web_psd.py](pour_over/web_psd.py)）**：
  - 提供無狀態 `GET /psd`、`POST /psd`、`POST /simulate-psd`（4 MiB、50,000 列上限、共用 4 併發名額、每請求隔離暫存目錄）。
  - 同時呈現全樣本與模型採用之 `d32` / `Dv50`（0.075–3.00 mm 9 桶分箱，與 `V60Params` 一致），並於套用前顯示等效球體排除體積占比（`< 0.075 mm` 與 `≥ 3.00 mm`）；直接匯入原格式 7 欄 CSV 時明確以 `5 px²` 預設假設估算偵測下限，不以樣本最小值代替。
  - 僅於使用者點擊「套用至沖煮」且最新模擬成功後才提交粒徑與結果；`POST /simulate-psd` 同步回傳同水溫、同分段注水與同讀值時間（180 s 或同一移開時間）之 `baseline_comparison`（同配方基準），並明示固定 Kinu 29 滲透率 `k` 與曲折度 `τ_tort` 下流速與停流時間對研磨粗細反應有限、僅屬未校準探索。支援「退回基準粒徑」與「重置基準」，且輸入錯誤、連線失敗或過期回應均不污染已提交狀態。
- **粒徑分析 — 照片分析（[pour_over/web_photo.py](pour_over/web_photo.py)、[pour_over/coffeegrindsize/](pour_over/coffeegrindsize/NOTICE.md)）**：
  - 引入上游 `coffeegrindsize`（`c9035edd`，MIT 授權）無 Qt／無 pandas 核心；`pyproject.toml` 宣告 `pillow>=12.1.1`。
  - 提供 `POST /photo/threshold`、`POST /photo/detect`（PNG / JPEG 上限 16 MiB、獨立 2 併發名額不阻塞沖煮模擬，EXIF 轉正、透明區域白底合成），支援比例尺參考線、選填多邊形 ROI（大圖避開 400 萬像素與 25 萬門檻像素上限）、閾值預覽、顆粒偵測、誤判移除、7 欄 CSV 匯出，以及轉入粒徑分析時延續 `min_surface_px` 計算偵測下限與截斷標記。
- **文件**：
  - 對外說明與範例見 [README.md](README.md)，本機網頁操作、輸出判讀與驗證指南見 [docs/reproducibility.md](docs/reproducibility.md#local-v60-web-simulator)，模型假設見 [docs/model.md](docs/model.md)。

## 驗證紀錄

- **隔離副本校準驗證**：正式校準 PASS，預處理修正維持 `t=0s reading_time_sigma_s 1->0.1`（既有物理模型、預處理與校準基準未變更）。
- **自動化測試與靜態檢查**：
  - 主目錄先前完整 Python 測試（`uv run --frozen python -m unittest discover -s tests`）：232 項中 231 項通過、1 項跳過；乾淨 worktree 執行為 218 項中 217 項通過、1 項跳過。
  - 前端語法與單元測試（`node --check pour_over/web_assets/app.js`、`node --test tests/test_web_ui.cjs`）：32 項全數通過。
  - 依賴鎖定與格式檢查：`uv lock --offline --check`、`uv run --frozen python -m compileall -q pour_over`、`ruff check`、`git diff --check` 皆通過。
- **瀏覽器實測驗收**：已涵蓋桌面與 390 px 行動版面、4 mm 合成團塊排除體積 62.78% 與同配方對照、100 px² 偵測下限 112.84 μm、非法配方／連線失敗／交錯請求，以及基準粒徑讀取失敗重置等情境。
