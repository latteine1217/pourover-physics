"""源自 coffeegrindsize（c9035edd）的預設參數與 cluster 視覺化函式。

What:
    提供與上游 Qt 桌面版完全一致的預設分析參數（`build_default_analysis_params`）
    以及將偵測結果疊繪在原圖上的 `render_cluster_map_image`。

Why:
    避免重複定義預設參數或重寫外框繪製邏輯，同時不引入任何 Qt / Tk 依賴。
    上游授權與修改紀錄見同目錄 LICENSE 與 NOTICE.md。
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from . import core

COFFEE_CELL_SIZE = 20.0


def build_default_analysis_params() -> core.AnalysisParams:
    """提供與 coffeegrindsize `qt_ui/config.py` 一致的預設分析參數。"""
    return core.AnalysisParams(
        threshold=58.8,
        max_cluster_axis=100.0,
        min_surface=5.0,
        min_roundness=0.0,
        reference_threshold=0.4,
        maxcost=0.35,
        quick=False,
        preprocess_mode="none",
        preprocess_strength=1.0,
        threshold_mode="global_blue",
        local_background_radius=64,
        split_mode="legacy_path",
        component_engine="legacy_quick",
        nsmooth=3,
    )


def render_cluster_map_image(source_image: Image.Image, analysis_result: core.AnalysisResult) -> Image.Image:
    """根據分析結果在來源影像上標出 cluster 邊界與中心（源自 coffeegrindsize_gui_support.py）。"""
    cluster_map_display = np.array(source_image.convert("RGB"))

    for cluster in analysis_result.clusters:
        xlist = cluster.xlist
        ylist = cluster.ylist

        xmin = int(xlist.min())
        xmax = int(xlist.max())
        ymin = int(ylist.min())
        ymax = int(ylist.max())

        cluster_mask = np.zeros((xmax - xmin + 1, ymax - ymin + 1), dtype=bool)
        cluster_mask[xlist - xmin, ylist - ymin] = True

        padded_mask = np.pad(cluster_mask.astype(np.uint8), 1, mode="constant")
        neighbor_count = (
            padded_mask[:-2, :-2]
            + padded_mask[:-2, 1:-1]
            + padded_mask[:-2, 2:]
            + padded_mask[1:-1, :-2]
            + padded_mask[1:-1, 1:-1]
            + padded_mask[1:-1, 2:]
            + padded_mask[2:, :-2]
            + padded_mask[2:, 1:-1]
            + padded_mask[2:, 2:]
        )
        boundary_mask = cluster_mask & (neighbor_count < 9)

        cluster_slice = cluster_map_display[xmin : xmax + 1, ymin : ymax + 1]
        cluster_slice[boundary_mask] = np.array([255, 0, 0], dtype=np.uint8)

        xmean = int(round(cluster.xmean))
        ymean = int(round(cluster.ymean))
        cluster_map_display[xmean, ymean, 0] = 80
        cluster_map_display[xmean, ymean, 1] = 80
        cluster_map_display[xmean, ymean, 2] = 255

    return Image.fromarray(cluster_map_display)
