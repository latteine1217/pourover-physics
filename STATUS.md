# V60 本機單杯模擬與粒徑分析狀態

目前版本以 [Kinu 29 4:12 影片校準基準](docs/experiment_log.md#baseline-current) 為參考案例，整合單杯 V60 本機沖煮模擬、CSV 粒徑分析與離線照片粒徑分析。

啟動方式：於專案根目錄執行 `uv run v60`，自動開啟瀏覽器至 `http://127.0.0.1:8765/`（被占用時改用下一個可用 port，終端印出實際網址；僅限本機連線，無跨請求狀態留存）。`uv run python -m pour_over.web` 為等價方式。

## 目前狀態

- **沖煮模擬（[pour_over/web.py](pour_over/web.py)、[pour_over/web_assets/](pour_over/web_assets/)）**：
  - 預設載入 `GET /baseline` 重播 Kinu 29 4:12 影片逐秒注水與校準狀態；編輯水溫、注水時間軸或移開濾杯設定後，於最後一次編輯 350 ms 後自動切換至分段等速模擬（`POST /simulate`），本屏不設模擬主按鈕，伺服器或模擬失敗時於結果卡顯示原因與唯一的「重試」。
  - 版面由上而下為條件列（水溫、粒徑來源名稱與迷你分布、移開濾杯）、注水時間軸與結果卡。時間軸是唯一的配方編輯器：段落可拖曳、左右把手調整開始或結束、方向鍵移動與 Delete 刪除，「＋」新增段落預設為前一段結束後 15 s、持續 10 s、60 mL；無效段落仍以錯誤樣式留在時間軸上供選取修正。結果卡主指標為杯量、TDS、萃取率，次指標為停流、杯溫，自訂模式下每格並列「基準杯（實測）｜這杯」。
  - 移開濾杯為分段控制「排到停流｜指定時間移開」，後者帶入最後一段注水結束後 30 s（上限 180 s），時間軸上的「移開」標記可拖曳或以方向鍵調整。未移開時以 180 s 讀值；指定移開時間（`remove_at`，1–180 s 且不早於最後注水結束）時模擬止於移開時刻並在該時刻讀杯量、杯溫、TDS 與萃取率，杯中溶質依杯量對應床層累積出液計算，移開時仍在濾杯內的水以「濾杯殘留」顯示。含讀值時間、有效杯門檻、停流判定與 TDS 分母說明。
- **粒徑分析 — 基準與 CSV 來源（[pour_over/web_psd.py](pour_over/web_psd.py)）**：
  - 粒徑頁頂部的分段控制「基準｜CSV｜照片」切換資料來源；CSV 以「選擇檔案」或拖放匯入，檔案錯誤時按鈕改為「重新選擇」。分布圖下方的套用列顯示狀態與「套用至沖煮」（套用中顯示「套用中…」、失敗改「重試」、已套用改「回到沖煮查看結果」）；分箱明細、計算方式、套用條件收在三個揭露。
  - 提供無狀態 `GET /psd`、`POST /psd`、`POST /simulate-psd`（4 MiB、50,000 列上限、共用 4 併發名額、每請求隔離暫存目錄）。
  - 同時呈現全樣本與模型採用之 `d32` / `Dv50`（0.075–3.00 mm 9 桶分箱，與 `V60Params` 一致），並於套用前顯示等效球體排除體積占比（`< 0.075 mm` 與 `≥ 3.00 mm`）；直接匯入原格式 7 欄 CSV 時明確以 `5 px²` 預設假設估算偵測下限，不以樣本最小值代替。
  - 僅於使用者點擊「套用至沖煮」且最新模擬成功後才提交粒徑與結果；`POST /simulate-psd` 同步回傳同水溫、同分段注水與同讀值時間（180 s 或同一移開時間）之 `baseline_comparison`（同配方基準），並明示固定 Kinu 29 滲透率 `k` 與曲折度 `τ_tort` 下流速與停流時間對研磨粗細反應有限、僅屬未校準探索。沖煮頁粒徑來源旁的「退回基準粒徑」、粒徑頁套用列的「退回基準」與頁首「重置基準」皆可回到基準粒徑，且輸入錯誤、連線失敗或過期回應均不污染已提交狀態。
- **粒徑分析 — 照片分析（[pour_over/web_photo.py](pour_over/web_photo.py)、[pour_over/coffeegrindsize/](pour_over/coffeegrindsize/NOTICE.md)）**：
  - 引入上游 `coffeegrindsize`（`c9035edd`，MIT 授權）無 Qt／無 pandas 核心；`pyproject.toml` 宣告 `pillow>=12.1.1`。
  - 介面為步驟條（比例尺、範圍、偵測、修正與匯出），每步只展開目前步驟並只有一個主按鈕，已完成步驟收成一行摘要；預覽區即拖放區。
  - 提供 `POST /photo/threshold`、`POST /photo/detect`（PNG / JPEG 上限 16 MiB、獨立 2 併發名額不阻塞沖煮模擬，EXIF 轉正、透明區域白底合成），支援比例尺參考線、選填多邊形 ROI（大圖避開 400 萬像素與 25 萬門檻像素上限）、閾值預覽、顆粒偵測、誤判移除、7 欄 CSV 匯出，以及轉入粒徑分析時延續 `min_surface_px` 計算偵測下限與截斷標記。
- **文件**：
  - 對外說明與範例見 [README.md](README.md)，本機網頁操作、輸出判讀與驗證指南見 [docs/reproducibility.md](docs/reproducibility.md#local-v60-web-simulator)，介面設計（各屏唯一重點、狀態與驗收）見 [docs/design.md](docs/design.md)，模型假設見 [docs/model.md](docs/model.md)。

## 已知限制與下一步

- `uv run v60` 只能在 clone 的 repo 內使用：wheel 不含 `data/`，資料路徑以 repo 相對位置解析。免 clone 安裝（打包網頁所需的 5 個資料檔、約 220 KB）、PWA 安裝與雙擊啟動檔已評估，使用者選擇暫不做。
- `uv build` 產生的 sdist 會帶入整個 `data/`；要發布時需另設排除規則。
- 啟動後匯入 scipy 期間（約前 0.3 s）按 Ctrl+C 會印出 `KeyboardInterrupt` traceback；修正需改 `pour_over/__init__.py` 的匯入方式。經 `uv run` 結束時結束碼偶爾為 130（uv 轉發訊號），直接執行 `.venv/bin/v60` 為 0。
- 埠探測無法偵測「他人已 bind `0.0.0.0` 但尚未 listen」的瞬間。
- 尚未在真實瀏覽器逐一走過：照片上傳後步驟 2–4、CSV 套用完整流程、模擬失敗的「重試」畫面（目前由 DOM 模擬測試與 worker 截圖涵蓋）。

## 驗證紀錄

- **隔離副本校準驗證**：正式校準 PASS，預處理修正維持 `t=0s reading_time_sigma_s 1->0.1`（既有物理模型、預處理與校準基準未變更）。
- **自動化測試與靜態檢查**：
  - 完整 Python 測試（`uv run --frozen python -m unittest discover -s tests`）：2026-12-29 於 `5163383` 乾淨 worktree 為 234 項通過（1 項跳過），主目錄含未 commit 的 theory audit 測試為 248 項通過（1 項跳過）。
  - 前端語法與單元測試（`node --check pour_over/web_assets/app.js`、`node --test tests/test_web_ui.cjs tests/test_web_ui_brew.cjs tests/test_web_ui_psd.cjs`）：55 項全數通過。
  - 依賴鎖定與格式檢查：`uv lock --offline --check`、`uv run --frozen python -m compileall -q pour_over`、`ruff check`、`git diff --check` 皆通過。
- **瀏覽器實測驗收**：已涵蓋桌面與 390 px 行動版面、4 mm 合成團塊排除體積 62.78% 與同配方對照、100 px² 偵測下限 112.84 μm、非法配方／連線失敗／交錯請求，以及基準粒徑讀取失敗重置等情境。
