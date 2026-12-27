# Third-Party Notice — `coffeegrindsize`

本目錄包含引入自 `coffeegrindsize` 的無 Qt 粒子影像偵測核心與輔助函式，以供本機 V60 網頁介面於離線環境直接執行照片粒徑分析。

## 上游來源與授權

- **原專案與原作者**：[jgagneastro/coffeegrindsize](https://github.com/jgagneastro/coffeegrindsize)，Copyright (c) 2018 Jonathan Gagné，授權為 MIT License（完整條文見同目錄 [LICENSE](LICENSE)）。
- **分叉沿革**：經 [csatt/coffeegrindsize](https://github.com/csatt/coffeegrindsize) 延伸，再由 [latteine1217/coffeegrindsize](https://github.com/latteine1217/coffeegrindsize) 維護。
- **引入基準 commit**：`c9035eddb9c2dcddcc66a6e3144fd3a5b8257ebc`（`c9035edd`）。

## 引入檔案與最小改動說明

1. `core.py`（源自 `coffeegrindsize_core.py`）：
   - 僅將原本依賴 `pandas.DataFrame` 的 CSV 讀寫函式（`to_dataframe`、`from_dataframe`、`load_particle_data_csv`、`build_statistics_dataframe`、`save_particle_bundle`）改寫為 Python 標準函式庫 `csv` 介面（新增 `to_csv_text`、`from_csv_rows` 等），使專案維持無 `pandas`、無 Qt 依賴。
   - **未改動**任何前處理、門檻化、連通分群、分團、幾何量測與統計公式。
2. `render.py`（源自 `coffeegrindsize_gui_support.py` 的 `render_cluster_map_image` 與 `qt_ui/config.py` 的 `build_default_analysis_params`、`COFFEE_CELL_SIZE`）：
   - 保留原預設參數與 cluster 外框／中心繪圖邏輯，僅移除桌面 Qt / Tk UI 依賴。
3. 未引入上游圖片範例、測試素材或桌面打包腳本。
