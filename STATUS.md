# V60 本機單杯模擬與粒徑分析

2026-12-28，基於 `5b7c55f`（原基準 `82deb90` / `f074fd2`）的 Kinu 29 4:12 影片案例。本機版已完成沖煮模擬、CSV 粒徑分析、照片粒徑分析整合與 5 項 PSD 顯示／比較／狀態同步修復；以 `uv run python -m pour_over.web` 啟動，瀏覽 `http://127.0.0.1:8765/`。

## 目前狀態（本機版已整合並完成 5 項修復）

- **第一階段（CSV → 分布 → 明確套用沖煮）**：
  - `pour_over/web_psd.py` 與無狀態端點 `GET /psd`、`POST /psd`、`POST /simulate-psd`（上限 4 MiB、4 併發 `BoundedSemaphore`、暫存目錄隔離處理後清理），保留原 `GET /baseline`、`POST /simulate`（4 KiB 上限）與既有物理模型不變。
  - 粒徑頁維持全樣本 `d32` / `Dv50`（標示母體）並並列模型採用之 `model_d32_mm` / `model_dv50_mm`（沿用 `V60Params` 分箱加權與線性插值，與 `params.d32` / `params.Dv50` 一致）；以既有等效球體體積規則輸出並於套用前顯示低於 `0.075 mm` 與高於等於 `3.00 mm` 的排除體積占比與顆數（不以隱藏門檻遮蔽），沖煮頁來源卡與揭露改用模型採用值並顯示入箱數。
  - `POST /simulate-psd` 同步回傳同配方、基準粒徑、180 s 讀值之 `baseline_comparison`（不更動原 `/simulate` 與 `/baseline`）；沖煮頁並列顯示同配方基準與差值（缺值顯示 `—`，不造數字），並明示切換自逐秒影片重播改為分段等速與 180 s 讀值之差異不可歸因粒徑，以及固定 Kinu 29 滲透率與曲折度下流速、停流時間對研磨粗細的反應受到限制、僅限未校準探索。
- **第二階段（照片分析整合與偵測下限延續）**：
  - 於 `pour_over/coffeegrindsize/` 引入上游 `coffeegrindsize`（`c9035edd`）無 Qt / 無 pandas 偵測與外框繪製核心，保留 MIT `LICENSE` 與 `NOTICE.md`；`pyproject.toml` 顯式宣告 `pillow>=12.1.1` 並以最小差異更新 `uv.lock`。
  - `pour_over/web_photo.py` 與 `POST /photo/threshold`、`POST /photo/detect`（獨立 2 併發 `photo_slots`，不阻塞沖煮模擬）回傳 `min_surface_px`，並由照片轉入 `/psd` 與套用 `/simulate-psd` 延續至面積等效偵測下限 `2√(A/π)/px_per_mm` 與截斷標記；直接匯入原格式 CSV 無此資訊時明示 `5 px²` 預設假設（不以樣本最小值代替），匯出 CSV 維持原 7 欄相容，前後端皆驗證非法 `min_surface`。
- **狀態同步防線（前端）**：
  - `appliedPsd`、來源卡、揭露、同配方比較與模擬結果僅於最新成功回應後同步提交；輸入無效（如 102°C）、網路／伺服器失敗、A→B 失敗、退回失敗、拖曳中斷、重置與過期回應均維持原已提交狀態並以明確待處理／失敗文字標示，不改已成功顯示數值，後續編輯不會偷偷套用失敗樣本。

## 已完成驗證與待辦

- **隔離副本校準驗證**（基於 `5b7c55f` 隔離副本，由 orchestrator 執行）：正式校準 PASS，診斷與圖表已輸出，預處理修正為 `t=0s reading_time_sigma_s 1→0.1`（既有物理模型與預處理未變）。
- **自動化測試與檢查**：
  - `uv lock --offline --check`：pass
  - `uv run --frozen python -m compileall -q pour_over`：pass
  - `uv run --frozen python -m unittest discover -s tests`：218 項中 217 項通過、1 項依既有條件跳過
  - `node --check pour_over/web_assets/app.js`：pass
  - `node --test tests/test_web_ui.cjs`：28 項全數通過
  - `ruff check`（變更 Python 檔）：pass
  - `git diff --check`：pass
- **瀏覽器實測驗收**：已通過桌面與 390 px 版面、4 mm 顆粒排除體積 62.78% 與同配方對照、100 px² 偵測下限 112.84 μm、錯誤配方／連線失敗／交錯請求和基準粒徑讀取失敗重置的瀏覽器實測。
