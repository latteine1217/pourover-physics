# V60 本機單杯模擬與粒徑分析

2026-12-28，基準為 `82deb90`（基於 `f074fd2`）的 Kinu 29 4:12 影片案例。本機版已完成沖煮模擬、CSV 粒徑分析與照片粒徑分析整合；以 `uv run python -m pour_over.web` 啟動，瀏覽 `http://127.0.0.1:8765/`。

## 目前狀態（本機版已整合）

- **第一階段（CSV → 分布 → 明確套用沖煮）**：
  - `pour_over/web_psd.py` 與無狀態端點 `GET /psd`、`POST /psd`、`POST /simulate-psd`（上限 4 MiB、4 併發 `BoundedSemaphore`、暫存目錄隔離處理後清理），保留原 `GET /baseline`、`POST /simulate`（4 KiB 上限）與既有物理模型不變。
  - 「沖煮模擬」「粒徑分析」兩分頁支援鍵盤操作、桌面與 390px 窄螢幕（精簡 `B1–B9` 刻度與區間讀值）、無遠端資源、跨頁籤記憶體隔離；僅按「套用至沖煮」才保留當前水溫與注水並切換至 `/simulate-psd`，明確揭露固定 Kinu 29 `k` 與 `tau_tort`、未校準探索情境；「退回基準粒徑」與「重置基準」同步還原狀態與來源文字。
- **第二階段（照片分析整合）**：
  - 於 `pour_over/coffeegrindsize/` 引入上游 `coffeegrindsize`（`c9035edd`）無 Qt / 無 pandas 偵測與外框繪製核心，保留 MIT `LICENSE` 與 `NOTICE.md`；`pyproject.toml` 顯式宣告 `pillow>=12.1.1` 並以最小差異更新 `uv.lock`。
  - 新增 `pour_over/web_photo.py` 與獨立無狀態端點 `POST /photo/threshold`、`POST /photo/detect`（獨立 2 併發 `photo_slots`，不阻塞沖煮模擬；限制 16 MiB 原檔 / 22 MiB JSON body、2,500 萬解碼像素、400 萬分析像素與 25 萬門檻像素工作量；Pillow 嚴格驗證 PNG / JPEG、EXIF 轉正並與前端一致以白底合成透明通道，全圖超限時仍可框選 ROI 並以包圍盒裁切後平移回原圖像素座標）。
  - 於「粒徑分析」分頁整合「CSV 匯入／照片分析」子模式：支援上傳 PNG / JPEG、畫參考線輸入 mm 或直接填 `px/mm`（縮放平移嚴守原始像素座標）、選填多邊形 ROI、閾值預覽、預設參數偵測、移除／復原誤判顆粒、下載標準 raw CSV 與一鍵「轉進粒徑分析」銜接分布與套用沖煮；比例尺／閾值／ROI／照片／排除清單變動皆即時撤銷舊預覽、偵測與衍生待套用資料（保留獨立 CSV 與已明確套用至沖煮的樣本）。

## 已完成驗證

- **隔離副本校準驗證**（基於 `f074fd2` 隔離副本）：既有物理模型與預處理未改（`t=0s reading_time_sigma_s` 1→0.1），校準診斷與圖表已產出。
- **瀏覽器實測驗收**：桌面與 390px 手機版通過；範例裁切偵測 `583` 顆，移除 `7` 顆誤判後轉入 `576` 顆並套用至沖煮；390px 參考線 `512 px / 5.12 mm = 100 px/mm` 與 4 點 ROI 流程驗證通過。
- **自動化測試與檢查**：
  - `uv lock --check --offline`：pass；`uv sync --frozen --offline`：pass
  - `MPLCONFIGDIR=.agent-team/mpl uv run --frozen python -m compileall pour_over`：pass
  - `MPLCONFIGDIR=.agent-team/mpl uv run --frozen python -m unittest discover -s tests`：214 項中 213 項通過、1 項依既有條件跳過
  - `node --check pour_over/web_assets/app.js`：pass
  - `node --test tests/test_web_ui.cjs`：24 項全數通過
  - `git diff --check`：pass
