"""本機介面專用的 PSD CSV 檢核、彙整與參數重建輔助函式。

What:
    將使用者上傳的 coffeegrindsize 原始顆粒 CSV（文字內容）在隔離暫存目錄中
    檢核並交由既有 `pour_over.psd` 管線重算摘要與模型分箱，再依既有
    `V60Params` 與 `k_beta_prior_from_psd()` 重建模擬參數。

Why:
    本機介面不得讀取客戶端傳入的任意路徑，也不得留存上傳檔或修改既有的
    `psd.py` / `params.py` 物理公式。此處僅做嚴格輸入防線、保留空桶的視覺化
    展開與無狀態暫存隔離。
"""

from __future__ import annotations

import csv
import io
import math
import tempfile
from dataclasses import replace
from pathlib import Path

from .psd import (
    DEFAULT_BIN_EDGES_MM,
    DETECTION_FLOOR_SURFACE_PX,
    infer_psd_bins,
    infer_psd_summary,
    load_psd_raw_csv,
    psd_overrides_for_model,
    save_psd_bins_csv,
)

MAX_PSD_BODY = 4 * 1024 * 1024
MAX_PSD_ROWS = 50_000
MAX_SOURCE_LEN = 80
MIN_SURFACE_PX_LO = 1.0
MIN_SURFACE_PX_HI = 10_000.0
BASELINE_PSD_SOURCE = "基準 · Kinu 29 4:12"
REQUIRED_RAW_COLUMNS = ("PIXEL_SCALE", "SHORT_AXIS", "LONG_AXIS", "SURFACE")
OPTIONAL_POSITIVE_COLUMNS = ("ROUNDNESS", "VOLUME")
STATS_CSV_COLUMNS = frozenset({"AVG_DIAM", "STD_DIAM", "AVG_SURF", "STD_SURF"})


def validate_min_surface(value: object) -> float | None:
    """檢核選填的偵測最小面積（px²）；未提供時回傳 None 以套用 5 px² 預設假設。"""
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("最小面積須為 1–10000 px² 的有限數值")
    num = float(value)
    if not (MIN_SURFACE_PX_LO <= num <= MIN_SURFACE_PX_HI):
        raise ValueError("最小面積須為 1–10000 px² 的有限數值")
    return num


def _model_scales_from_bins(model_bins: list[dict]) -> tuple[float, float]:
    """沿用 V60Params 分箱加權與線性內插公式計算模型實際採用的 d32 與 Dv50 [mm]。"""
    rows = sorted(model_bins, key=lambda r: float(r["d_lo_mm"]))
    vol_total = sum(max(float(r["volume_fraction"]), 0.0) for r in rows)
    if vol_total <= 0.0:
        raise ValueError("PSD 分箱的體積占比總和必須為正")
    surface_area_mm_inv = sum(
        (max(float(r["volume_fraction"]), 0.0) / vol_total)
        * float(r["surface_to_volume_mm_inv_vol_weighted"])
        for r in rows
    )
    model_d32_mm = 6.0 / max(surface_area_mm_inv, 1e-12)

    target = 0.50 * vol_total
    cumulative = 0.0
    model_dv50_mm = float(rows[-1]["d_hi_mm"])
    for row in rows:
        weight = max(float(row["volume_fraction"]), 0.0)
        d_lo = float(row["d_lo_mm"])
        d_hi = float(row["d_hi_mm"])
        next_cumulative = cumulative + weight
        if target <= next_cumulative or row is rows[-1]:
            if weight <= 1e-12:
                model_dv50_mm = d_hi
            else:
                frac = min(max((target - cumulative) / weight, 0.0), 1.0)
                model_dv50_mm = d_lo + frac * (d_hi - d_lo)
            break
        cumulative = next_cumulative
    return model_d32_mm, model_dv50_mm


def sanitize_source_name(name: object, default: str = "自訂 CSV") -> str:
    """只保留純顯示檔名，移除任何路徑成分與控制字元。"""
    if name is None:
        return default
    if not isinstance(name, str):
        raise ValueError("檔名格式錯誤")
    cleaned = name.replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32).strip()
    return cleaned[:MAX_SOURCE_LEN] if cleaned else default


def validate_psd_csv_text(csv_text: object) -> str:
    """嚴格檢核 coffeegrindsize 原始顆粒 CSV，拒絕缺欄、非正、非有限或混合比例尺。"""
    if not isinstance(csv_text, str):
        raise ValueError("請提供 CSV 文字內容")
    if "\x00" in csv_text:
        raise ValueError("CSV 含有無效字元，請重新匯出原始顆粒檔")
    text = csv_text[1:] if csv_text.startswith("\ufeff") else csv_text
    if not text.strip():
        raise ValueError("CSV 檔案為空，請上傳原始顆粒檔 PSD_export_data.csv")

    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    try:
        fieldnames = reader.fieldnames
    except csv.Error as exc:
        raise ValueError("CSV 標題格式錯誤或欄位過長，請確認原始檔案") from exc
    if not fieldnames or any(name is None for name in fieldnames):
        raise ValueError("無法辨識 CSV 標題列")
    field_set = set(fieldnames)
    missing = [col for col in REQUIRED_RAW_COLUMNS if col not in field_set]
    if missing:
        if STATS_CSV_COLUMNS.issubset(field_set):
            raise ValueError("這是統計摘要檔（_stats.csv），請改選原始顆粒檔 PSD_export_data.csv")
        raise ValueError(f"CSV 缺少必要欄位：{', '.join(missing)}")
    if any(fieldnames.count(col) != 1 for col in REQUIRED_RAW_COLUMNS):
        raise ValueError("CSV 標題含重複的必要欄位")
    optional_cols = tuple(col for col in OPTIONAL_POSITIVE_COLUMNS if col in field_set)
    if any(fieldnames.count(col) != 1 for col in optional_cols):
        raise ValueError("CSV 標題含重複的粒子欄位")
    checked_cols = REQUIRED_RAW_COLUMNS + optional_cols

    scales: set[float] = set()
    row_count = 0
    try:
        for row_index, row in enumerate(reader, start=2):
            row_count += 1
            if row_count > MAX_PSD_ROWS:
                raise ValueError(f"顆粒數超過上限（{MAX_PSD_ROWS:,} 筆）")
            if None in row:
                raise ValueError(f"第 {row_index} 列欄位數與標題不符")
            for col in checked_cols:
                raw_val = row.get(col)
                if raw_val is None or not raw_val.strip():
                    raise ValueError(f"第 {row_index} 列缺少 {col} 數值")
                try:
                    value = float(raw_val)
                except ValueError as exc:
                    raise ValueError(f"第 {row_index} 列的 {col} 不是有效數字") from exc
                if not math.isfinite(value) or value <= 0.0:
                    raise ValueError(f"第 {row_index} 列的 {col} 須為正的有限數值")
                if col == "PIXEL_SCALE":
                    scales.add(value)
                    if len(scales) > 1:
                        raise ValueError("PIXEL_SCALE 不唯一，無法決定絕對粒徑尺度")
    except csv.Error as exc:
        raise ValueError("CSV 格式錯誤或欄位過長，請確認原始顆粒檔 PSD_export_data.csv") from exc

    if row_count == 0:
        raise ValueError("CSV 不含任何顆粒資料")
    return text


def _format_psd_payload(
    raw: dict,
    summary: dict,
    model_bins: list[dict],
    *,
    source: str,
    is_baseline: bool,
    min_surface_px: float | None = None,
) -> dict:
    """組裝前端顯示與驗證所需的 PSD 摘要與完整 9 桶分布（含空桶與截斷標記）。"""
    lo_edge = float(DEFAULT_BIN_EDGES_MM[0])
    hi_edge = float(DEFAULT_BIN_EDGES_MM[-1])
    pixel_scale = float(summary["pixel_scale_px_per_mm"])
    # 偵測下限沿用面積等效直徑 2*sqrt(A/pi)/px_per_mm；未提供 min_surface 時明示 5 px² 預設假設，
    # 絕不以樣本內最小顆粒面積代替。
    detection_floor_assumed = min_surface_px is None
    surface_px = float(DETECTION_FLOOR_SURFACE_PX) if detection_floor_assumed else float(min_surface_px)
    detection_floor = 2.0 * math.sqrt(surface_px / math.pi) / pixel_scale

    below_count = 0
    above_count = 0
    total_volume = 0.0
    below_volume = 0.0
    above_volume = 0.0
    for particle in raw["particles"]:
        diam = particle["diameter_eq_mm"]
        vol = float(particle["volume_mm3"])
        total_volume += vol
        if diam < lo_edge:
            below_count += 1
            below_volume += vol
        elif diam >= hi_edge:
            above_count += 1
            above_volume += vol
    in_range_count = int(summary["particle_count"]) - below_count - above_count
    below_vol_frac = below_volume / total_volume if total_volume > 0.0 else 0.0
    above_vol_frac = above_volume / total_volume if total_volume > 0.0 else 0.0
    out_vol_frac = (below_volume + above_volume) / total_volume if total_volume > 0.0 else 0.0
    model_d32_mm, model_dv50_mm = _model_scales_from_bins(model_bins)

    bins_by_index = {int(item["bin_index"]): item for item in model_bins}
    full_bins = []
    for idx, (lo, hi) in enumerate(zip(DEFAULT_BIN_EDGES_MM[:-1], DEFAULT_BIN_EDGES_MM[1:])):
        row = bins_by_index.get(idx)
        full_bins.append({
            "bin_index": idx,
            "d_lo_mm": float(lo),
            "d_hi_mm": float(hi),
            "d_mid_mm": 0.5 * (float(lo) + float(hi)),
            "particle_count": int(row["particle_count"]) if row else 0,
            "num_fraction": float(row["num_fraction"]) if row else 0.0,
            "volume_fraction": float(row["volume_fraction"]) if row else 0.0,
            "censored": bool(float(lo) < detection_floor),
        })

    return {
        "source": source,
        "is_baseline": is_baseline,
        "particle_count": int(summary["particle_count"]),
        "in_range_count": in_range_count,
        "below_range_count": below_count,
        "above_range_count": above_count,
        "d32_mm": float(summary["model_d32_mm"]),
        "dv50_mm": float(summary["model_Dv50_mm"]),
        "model_d32_mm": float(model_d32_mm),
        "model_dv50_mm": float(model_dv50_mm),
        "below_range_volume_fraction": float(below_vol_frac),
        "above_range_volume_fraction": float(above_vol_frac),
        "out_of_range_volume_fraction": float(out_vol_frac),
        "pixel_scale_px_per_mm": pixel_scale,
        "um_per_px": float(summary["um_per_px"]),
        "detection_floor_mm": detection_floor,
        "detection_floor_surface_px": surface_px,
        "detection_floor_assumed": detection_floor_assumed,
        "bin_edges_mm": [float(edge) for edge in DEFAULT_BIN_EDGES_MM],
        "bins": full_bins,
    }


def _ensure_particles_in_bin_range(raw: dict) -> None:
    """在呼叫 infer_psd_bins 前先確認有顆粒落入分箱區間，避免錯誤訊息外洩暫存路徑。"""
    lo_edge = float(DEFAULT_BIN_EDGES_MM[0])
    hi_edge = float(DEFAULT_BIN_EDGES_MM[-1])
    if not any(lo_edge <= p["diameter_eq_mm"] < hi_edge for p in raw["particles"]):
        raise ValueError(f"沒有顆粒落在模型分箱範圍 {lo_edge:g}–{hi_edge:g} mm 內，請確認 PIXEL_SCALE 與原始檔案")


def analyze_psd_csv_file(
    raw_path: str | Path,
    *,
    source: str,
    is_baseline: bool,
    min_surface: object = None,
) -> dict:
    """從磁碟上的原始顆粒 CSV 計算完整摘要與 9 桶分布。"""
    validated_min_surface = validate_min_surface(min_surface)
    raw = load_psd_raw_csv(raw_path)
    _ensure_particles_in_bin_range(raw)
    summary = infer_psd_summary(raw_path)
    model_bins = infer_psd_bins(raw_path)
    return _format_psd_payload(
        raw, summary, model_bins,
        source=source,
        is_baseline=is_baseline,
        min_surface_px=validated_min_surface,
    )


def analyze_psd_csv_text(
    csv_text: object,
    *,
    filename: object = None,
    min_surface: object = None,
) -> dict:
    """在隔離暫存目錄中驗證並解析上傳的原始顆粒 CSV。"""
    source = sanitize_source_name(filename)
    validated_min_surface = validate_min_surface(min_surface)
    clean_csv = validate_psd_csv_text(csv_text)
    with tempfile.TemporaryDirectory(prefix="v60_psd_") as tmp_dir:
        raw_path = Path(tmp_dir) / "PSD_export_data.csv"
        raw_path.write_text(clean_csv, encoding="utf-8")
        return analyze_psd_csv_file(
            raw_path, source=source, is_baseline=False, min_surface=validated_min_surface,
        )


def build_params_from_psd_csv(
    base_params,
    raw_path: Path,
    bins_path: Path,
    *,
    temperature_C: float,
    min_surface: object = None,
):
    """依既有 PSD 管線重建 V60Params，固定其餘校準值並以新 PSD 先驗覆寫 k_beta。"""
    validated_min_surface = validate_min_surface(min_surface)
    raw = load_psd_raw_csv(raw_path)
    _ensure_particles_in_bin_range(raw)
    summary = infer_psd_summary(raw_path)
    model_bins = infer_psd_bins(raw_path)
    save_psd_bins_csv(bins_path, model_bins)
    overrides = psd_overrides_for_model(summary, bins_path)
    probe = replace(base_params, T_brew=temperature_C + 273.15, **overrides)
    params = replace(probe, k_beta=probe.k_beta_prior_from_psd())
    psd_payload = _format_psd_payload(
        raw, summary, model_bins,
        source="自訂 CSV",
        is_baseline=False,
        min_surface_px=validated_min_surface,
    )
    return params, psd_payload
