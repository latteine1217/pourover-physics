"""本機介面專用的照片粒徑分析輔助模組。

What:
    驗證使用者上傳的 PNG / JPEG 照片、選填 ROI 與偵測參數，呼叫引入自
    `coffeegrindsize`（c9035edd）的無 Qt 門檻化與顆粒偵測核心，輸出預覽圖、
    偵測結果圖、原始像素座標顆粒清單與標準 raw particle CSV。

Why:
    維持無狀態、無磁碟永久留存、不接受客戶端檔案路徑與嚴格資源上限
    （bytes、解碼像素、分析像素、門檻化工作量），讓大圖可透過 ROI 在本機安全
    執行而不阻塞沖煮模擬。
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import replace
import io
import math
from typing import Any

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from .coffeegrindsize import (
    AnalysisParams,
    AnalysisResult,
    Cluster,
    analysis_result_to_particle_data,
    analyze_clusters_with_params,
    build_default_analysis_params,
    render_cluster_map_image,
    summarize_clusters,
    threshold_source_image,
)

MAX_PHOTO_FILE_BYTES = 16 * 1024 * 1024
MAX_PHOTO_BODY = 22 * 1024 * 1024
MAX_PHOTO_DECODE_PIXELS = 25_000_000
MAX_ANALYSIS_PIXELS = 4_000_000
MAX_DETECT_THRESHOLDED_PIXELS = 250_000
MAX_DISPLAY_DIM = 1600
MIN_PHOTO_DIM = 8
MAX_ROI_VERTICES = 64
ALLOWED_PHOTO_FORMATS = frozenset({"PNG", "JPEG"})
ALLOWED_PREPROCESS_MODES = frozenset({"none", "median", "gaussian", "median_gaussian"})
ALLOWED_THRESHOLD_MODES = frozenset({"global_blue", "hybrid_blue", "local_blue"})
ALLOWED_SPLIT_MODES = frozenset({"legacy_path", "dark_core_seeds"})
ALLOWED_COMPONENT_ENGINES = frozenset({"legacy_quick", "grid_components"})


def _is_finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _bound_float(value: Any, low: float, high: float, label: str, *, strict_low: bool = False, strict_high: bool = False) -> float:
    if not _is_finite_number(value):
        raise ValueError(f"{label}須為有限數值")
    num = float(value)
    if (strict_low and num <= low) or (not strict_low and num < low):
        raise ValueError(f"{label}超出允許範圍")
    if (strict_high and num >= high) or (not strict_high and num > high):
        raise ValueError(f"{label}超出允許範圍")
    return num


def decode_validated_image(image_base64: object) -> Image.Image:
    """以 Pillow 嚴格驗證並解碼 PNG / JPEG 影像，同時依 EXIF 方向轉正。"""
    if not isinstance(image_base64, str) or not image_base64.strip():
        raise ValueError("請上傳 PNG 或 JPEG 照片")
    try:
        raw = base64.b64decode(image_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("照片編碼格式錯誤") from exc
    if not raw:
        raise ValueError("照片內容為空")
    if len(raw) > MAX_PHOTO_FILE_BYTES:
        raise ValueError(f"照片大小超過上限（{MAX_PHOTO_FILE_BYTES // (1024 * 1024)} MB）")

    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in ALLOWED_PHOTO_FORMATS:
                raise ValueError("僅支援 PNG 與 JPEG 圖片格式")
            if getattr(probe, "n_frames", 1) != 1:
                raise ValueError("不支援動態或多幀圖片")
            width, height = probe.size
            if width < MIN_PHOTO_DIM or height < MIN_PHOTO_DIM:
                raise ValueError(f"圖片尺寸過小（至少須 {MIN_PHOTO_DIM}×{MIN_PHOTO_DIM} 像素）")
            if width * height > MAX_PHOTO_DECODE_PIXELS:
                raise ValueError(
                    f"圖片像素數（{width}×{height}）超過解碼上限（{MAX_PHOTO_DECODE_PIXELS:,} 像素）"
                )
            probe.verify()

        with Image.open(io.BytesIO(raw)) as reopened:
            reopened.load()
            oriented = ImageOps.exif_transpose(reopened)
            # 含透明通道或 tRNS 透明色（含 RGB / L / P 模式）之影像統一以白色背景合成，
            # 與前端畫布顯示一致，避免透明區域被誤判為深色顆粒。
            has_alpha = oriented.mode in ("RGBA", "LA", "PA", "RGBa", "La") or "transparency" in oriented.info
            if has_alpha:
                rgba = oriented.convert("RGBA")
                white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                rgb = Image.alpha_composite(white_bg, rgba).convert("RGB")
            else:
                rgb = oriented.convert("RGB")
            if rgb.size[0] * rgb.size[1] > MAX_PHOTO_DECODE_PIXELS:
                raise ValueError(f"圖片像素數超過解碼上限（{MAX_PHOTO_DECODE_PIXELS:,} 像素）")
            return rgb
    except ValueError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ValueError("無效或損毀的圖片檔，請重新選擇 PNG 或 JPEG 照片") from exc


def parse_analysis_params(data: dict) -> AnalysisParams:
    """以 coffeegrindsize 預設參數為基底，驗證並套用允許覆寫的偵測參數。"""
    base = build_default_analysis_params()
    overrides: dict[str, Any] = {}

    if "params" in data and data["params"] is not None:
        raw_params = data["params"]
        if not isinstance(raw_params, dict):
            raise ValueError("偵測參數格式錯誤")
        allowed_keys = {
            "threshold", "max_cluster_axis", "min_surface", "min_roundness",
            "reference_threshold", "maxcost", "quick", "preprocess_mode",
            "preprocess_strength", "threshold_mode", "local_background_radius",
            "split_mode", "component_engine", "nsmooth",
        }
        if not set(raw_params.keys()) <= allowed_keys:
            raise ValueError("包含不支援的偵測參數")
        overrides.update(raw_params)

    if "threshold" in data and data["threshold"] is not None:
        overrides["threshold"] = data["threshold"]

    kwargs: dict[str, Any] = {}
    if "threshold" in overrides:
        kwargs["threshold"] = _bound_float(overrides["threshold"], 0.0, 100.0, "閾值", strict_low=True, strict_high=True)
    if "max_cluster_axis" in overrides:
        kwargs["max_cluster_axis"] = _bound_float(overrides["max_cluster_axis"], 5.0, 500.0, "最大半徑")
    if "min_surface" in overrides:
        kwargs["min_surface"] = _bound_float(overrides["min_surface"], 1.0, 10_000.0, "最小面積")
    if "min_roundness" in overrides:
        kwargs["min_roundness"] = _bound_float(overrides["min_roundness"], 0.0, 1.0, "最小圓度")
    if "reference_threshold" in overrides:
        kwargs["reference_threshold"] = _bound_float(overrides["reference_threshold"], 0.0, 1.0, "參考門檻")
    if "maxcost" in overrides:
        kwargs["maxcost"] = _bound_float(overrides["maxcost"], 0.0, 10.0, "分團成本上限")
    if "quick" in overrides:
        if type(overrides["quick"]) is not bool:
            raise ValueError("快速模式須為布林值")
        kwargs["quick"] = overrides["quick"]
    if "preprocess_mode" in overrides:
        mode = overrides["preprocess_mode"]
        if not isinstance(mode, str) or mode not in ALLOWED_PREPROCESS_MODES:
            raise ValueError("不支援的前處理模式")
        kwargs["preprocess_mode"] = mode
    if "preprocess_strength" in overrides:
        kwargs["preprocess_strength"] = _bound_float(overrides["preprocess_strength"], 0.0, 10.0, "前處理強度", strict_low=True)
    if "threshold_mode" in overrides:
        mode = overrides["threshold_mode"]
        if not isinstance(mode, str) or mode not in ALLOWED_THRESHOLD_MODES:
            raise ValueError("不支援的門檻模式")
        kwargs["threshold_mode"] = mode
    if "local_background_radius" in overrides:
        radius = _bound_float(overrides["local_background_radius"], 2.0, 256.0, "局部背景半徑")
        kwargs["local_background_radius"] = int(round(radius))
    if "split_mode" in overrides:
        mode = overrides["split_mode"]
        if not isinstance(mode, str) or mode not in ALLOWED_SPLIT_MODES:
            raise ValueError("不支援的分團模式")
        kwargs["split_mode"] = mode
    if "component_engine" in overrides:
        engine = overrides["component_engine"]
        if not isinstance(engine, str) or engine not in ALLOWED_COMPONENT_ENGINES:
            raise ValueError("不支援的連通引擎")
        kwargs["component_engine"] = engine
    if "nsmooth" in overrides:
        nsmooth = _bound_float(overrides["nsmooth"], 1.0, 25.0, "平滑視窗")
        kwargs["nsmooth"] = int(round(nsmooth))

    return replace(base, **kwargs)


def parse_roi_polygon(raw_roi: object, width: int, height: int) -> tuple[np.ndarray, np.ndarray] | None:
    """檢核選填 ROI 多邊形並閉合回傳原始像素座標 (alpha=x, beta=y)。"""
    if raw_roi is None:
        return None
    if not isinstance(raw_roi, list) or not 3 <= len(raw_roi) <= MAX_ROI_VERTICES:
        raise ValueError(f"ROI 須為 3–{MAX_ROI_VERTICES} 個頂點的多邊形")

    xs: list[float] = []
    ys: list[float] = []
    for pt in raw_roi:
        if not isinstance(pt, list) or len(pt) != 2:
            raise ValueError("ROI 頂點格式須為 [x, y]")
        x, y = pt
        if not (_is_finite_number(x) and _is_finite_number(y)):
            raise ValueError("ROI 頂點須為有限數值")
        fx, fy = float(x), float(y)
        if not (0.0 <= fx <= width and 0.0 <= fy <= height):
            raise ValueError("ROI 頂點超出原圖像素範圍")
        xs.append(fx)
        ys.append(fy)

    # 鞋帶公式檢查多邊形面積，拒絕共線或退化多邊形。
    area2 = sum(xs[i] * ys[(i + 1) % len(xs)] - xs[(i + 1) % len(xs)] * ys[i] for i in range(len(xs)))
    if abs(area2) * 0.5 < 1.0:
        raise ValueError("ROI 面積過小或退化，請重新框選有效區域")

    # 依 coffeegrindsize points_along_polygon 契約閉合多邊形。
    xs.append(xs[0])
    ys.append(ys[0])
    return np.array(xs, dtype=float), np.array(ys, dtype=float)


def _crop_to_roi_bbox(
    image: Image.Image,
    poly_alpha: np.ndarray,
    poly_beta: np.ndarray,
    params: AnalysisParams,
) -> tuple[Image.Image, np.ndarray, np.ndarray, int, int]:
    """將 ROI 裁切至緊密包圍盒（含濾波所需邊距），與全圖計算逐像素等價且大幅省時。"""
    width, height = image.size
    pad = 2
    if params.preprocess_mode != "none" or params.threshold_mode != "global_blue":
        filter_pad = int(round(params.preprocess_strength)) * 4 + 4
        local_pad = params.local_background_radius + 4 if params.threshold_mode != "global_blue" else 0
        pad = max(pad, filter_pad, local_pad)

    x0 = max(0, int(math.floor(float(poly_alpha.min()))) - pad)
    y0 = max(0, int(math.floor(float(poly_beta.min()))) - pad)
    x1 = min(width, int(math.ceil(float(poly_alpha.max()))) + pad + 1)
    y1 = min(height, int(math.ceil(float(poly_beta.max()))) + pad + 1)
    sub_img = image.crop((x0, y0, x1, y1))
    return sub_img, poly_alpha - x0, poly_beta - y0, x0, y0


def _encode_display_png(image: Image.Image) -> str:
    """只縮放回傳瀏覽器顯示用的預覽圖，絕不影響量測與偵測解析度。"""
    width, height = image.size
    longest = max(width, height)
    display = image
    if longest > MAX_DISPLAY_DIM:
        scale = MAX_DISPLAY_DIM / float(longest)
        new_size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
        display = image.resize(new_size, resample=Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    display.save(buf, format="PNG", optimize=False)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _shift_analysis_result(result: AnalysisResult, x_offset: int, y_offset: int) -> AnalysisResult:
    """將 ROI 局部偵測結果平移回原圖像素座標系（xlist=row/y, ylist=col/x）。"""
    if x_offset == 0 and y_offset == 0:
        return result
    shifted_clusters: list[Cluster] = []
    for cluster in result.clusters:
        shifted_clusters.append(
            Cluster(
                cluster_id=cluster.cluster_id,
                surface=cluster.surface,
                xlist=cluster.xlist + y_offset,
                ylist=cluster.ylist + x_offset,
                long_axis=cluster.long_axis,
                roundness=cluster.roundness,
                volume=cluster.volume,
                short_axis=cluster.short_axis,
                xmean=float(cluster.xmean) + y_offset,
                ymean=float(cluster.ymean) + x_offset,
                xstart=int(cluster.xstart) + y_offset,
                ystart=int(cluster.ystart) + x_offset,
                zlist=cluster.zlist,
                iclust_filtered=cluster.iclust_filtered,
                iclust=cluster.iclust,
                maxcost_along_path=cluster.maxcost_along_path,
                cost=cluster.cost,
            )
        )
    return summarize_clusters(shifted_clusters)


def _run_threshold_core(
    image: Image.Image,
    params: AnalysisParams,
    roi: tuple[np.ndarray, np.ndarray] | None,
    *,
    enforce_analysis_limit: bool = False,
):
    """對全圖或 ROI 包圍盒執行原演算法門檻化，回傳 working 結果與偏移量。"""
    if roi is not None:
        sub_img, sub_a, sub_b, x_off, y_off = _crop_to_roi_bbox(image, roi[0], roi[1], params)
    else:
        sub_img, sub_a, sub_b, x_off, y_off = image, None, None, 0, 0
    analysis_pixels = sub_img.size[0] * sub_img.size[1]
    if enforce_analysis_limit and analysis_pixels > MAX_ANALYSIS_PIXELS:
        raise ValueError(
            f"分析區域過大（{analysis_pixels:,} 像素），超過單次偵測上限（{MAX_ANALYSIS_PIXELS:,} 像素），請先圈選較小的 ROI 區域。"
        )
    try:
        thr = threshold_source_image(
            image=sub_img,
            threshold=params.threshold,
            polygon_alpha=sub_a,
            polygon_beta=sub_b,
            preprocess_mode=params.preprocess_mode,
            preprocess_strength=params.preprocess_strength,
            threshold_mode=params.threshold_mode,
            local_background_radius=params.local_background_radius,
        )
    except ValueError as exc:
        msg = str(exc)
        if "No Image Pixels" in msg:
            raise ValueError("ROI 區域內沒有有效影像像素，請重新框選。") from exc
        if "No Thresholded Pixels" in msg:
            raise ValueError("ROI 區域內沒有落入閾值的深色像素，請調高閾值或重新框選 ROI。") from exc
        raise
    return thr, sub_img, x_off, y_off, analysis_pixels


def run_photo_threshold(data: object) -> dict:
    """執行照片閾值預覽並回報工作量與 ROI 建議。"""
    if not isinstance(data, dict) or "image_base64" not in data or not set(data.keys()) <= {"image_base64", "threshold", "roi", "params"}:
        raise ValueError("請提供照片與閾值設定")
    image = decode_validated_image(data["image_base64"])
    width, height = image.size
    params = parse_analysis_params(data)
    roi = parse_roi_polygon(data.get("roi"), width, height)

    thr, _, x_off, y_off, analysis_pixels = _run_threshold_core(image, params, roi)
    thresholded_pixels = int(thr.mask_threshold[0].size)

    # 將門檻化像素疊繪回原圖尺寸以供顯示預覽。
    full_preview = np.array(image)
    rows = thr.mask_threshold[0] + y_off
    cols = thr.mask_threshold[1] + x_off
    full_preview[rows, cols, 0] = 255
    full_preview[rows, cols, 1] = 0
    full_preview[rows, cols, 2] = 0

    return {
        "width": width,
        "height": height,
        "background_median": float(thr.background_median),
        "thresholded_pixels": thresholded_pixels,
        "thresholded_fraction_pct": float(100.0 * thresholded_pixels / max(analysis_pixels, 1)),
        "analysis_pixels": int(analysis_pixels),
        "max_analysis_pixels": int(MAX_ANALYSIS_PIXELS),
        "max_detect_thresholded_pixels": int(MAX_DETECT_THRESHOLDED_PIXELS),
        "roi_required": bool(analysis_pixels > MAX_ANALYSIS_PIXELS),
        "exceeds_detect_workload": bool(thresholded_pixels > MAX_DETECT_THRESHOLDED_PIXELS),
        "preview_png_base64": _encode_display_png(Image.fromarray(full_preview)),
    }


def run_photo_detect(data: object) -> dict:
    """執行完整顆粒偵測並輸出外框圖、原始像素座標清單與標準 raw CSV。"""
    allowed = {"image_base64", "pixel_scale", "threshold", "roi", "params"}
    if not isinstance(data, dict) or "image_base64" not in data or "pixel_scale" not in data or not set(data.keys()) <= allowed:
        raise ValueError("請提供照片與有效的像素比例尺（px/mm）")
    pixel_scale = _bound_float(data["pixel_scale"], 0.0, 1e6, "比例尺（px/mm）", strict_low=True)
    image = decode_validated_image(data["image_base64"])
    width, height = image.size
    params = parse_analysis_params(data)
    roi = parse_roi_polygon(data.get("roi"), width, height)

    thr, sub_img, x_off, y_off, _ = _run_threshold_core(
        image, params, roi, enforce_analysis_limit=True,
    )
    thresholded_pixels = int(thr.mask_threshold[0].size)
    if thresholded_pixels > MAX_DETECT_THRESHOLDED_PIXELS:
        raise ValueError(
            f"閾值覆蓋達 {thresholded_pixels:,} 像素，超過單次偵測上限（{MAX_DETECT_THRESHOLDED_PIXELS:,} 像素），請調低閾值或縮小 ROI 區域。"
        )

    raw_result = analyze_clusters_with_params(
        blue_channel=thr.blue_channel,
        background_median=thr.background_median,
        mask_threshold=thr.mask_threshold,
        image_size=sub_img.size,
        params=params,
        mask_threshold_edge=thr.mask_threshold_edge,
    )
    if raw_result.nclusters == 0:
        raise ValueError("未偵測到有效顆粒，請調整閾值、背景對比或 ROI 區域。")

    full_result = _shift_analysis_result(raw_result, x_off, y_off)
    outlines_img = render_cluster_map_image(image, full_result)
    particle_data = analysis_result_to_particle_data(full_result, pixel_scale=pixel_scale)
    csv_text = particle_data.to_csv_text()

    clusters_payload = [
        {
            "id": int(cluster.cluster_id),
            # 依影像顯示習慣回傳水平 x (= ymean) 與垂直 y (= xmean) 原始像素座標。
            "x": float(cluster.ymean),
            "y": float(cluster.xmean),
            "bbox": [
                int(cluster.ylist.min()),
                int(cluster.xlist.min()),
                int(cluster.ylist.max()),
                int(cluster.xlist.max()),
            ],
            "surface": float(cluster.surface),
            "roundness": float(cluster.roundness),
            "short_axis": float(cluster.short_axis),
            "long_axis": float(cluster.long_axis),
            "volume": float(cluster.volume),
        }
        for cluster in full_result.clusters
    ]

    return {
        "width": width,
        "height": height,
        "pixel_scale": float(pixel_scale),
        "min_surface_px": float(params.min_surface),
        "background_median": float(thr.background_median),
        "thresholded_pixels": thresholded_pixels,
        "particle_count": int(full_result.nclusters),
        "surface_sum_px2": float(full_result.surfaces.sum()),
        "outlines_png_base64": _encode_display_png(outlines_img),
        "clusters": clusters_payload,
        "csv": csv_text,
    }
