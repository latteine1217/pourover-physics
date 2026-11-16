"""
fitting.py — 參數擬合模組

What:
  提供分階段與 multi-start 校準、summary 輸出及既有 fitting 入口。
  量測準備與 χ² 評估由 evaluation module 提供；繪圖由 viz module 提供。

Why:
  最佳化只負責搜尋與 stage 接受規則，不再維護量測評分或繪圖的第二套實作。
  舊 import 名稱保留為共用 implementation 的相容入口。
"""

import contextlib
import dataclasses
import csv
import itertools
import multiprocessing as mp
import os
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import matplotlib.pyplot as plt
from scipy.optimize import least_squares, minimize
from scipy.interpolate import interp1d

from .params import V60Params, PourProtocol, RoastProfile
from .core import simulate_brew
from .measured_io import (
    MEASURED_BED_HEIGHT_CM,
    MEASURED_VESSEL_EQUIV_ML,
    MEASURED_LIQUID_DRIPPER_LAMBDA,
    _meta_float,
    _measured_setup_overrides,
    load_brew_log_csv,
    protocol_from_brew_log,
)
from .observation import (
    mixed_cup_temperature_C,
    apply_outflow_lag,
)
from .viz import (
    plot_flow_fit_comparison,
    plot_fit_residuals,
    plot_results,
    plot_retention_comparison,
    plot_thermal_video_check,
)
from .calibration_state import (
    DEFAULT_PREF_FLOW_OPEN_RATE_FIXED,
    DEFAULT_PREF_FLOW_TAU_DECAY_FIXED,
    KBETA_PRIOR_SIGMA_DEX,
)

from .calibrated_state import (
    DEFAULT_MEASURED_FLOW_CSV,
    DEFAULT_MEASURED_FLOW_FIT_PLOT,
    DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
)


from .fit_config import (  # noqa: F401 - 保留既有 import 名稱
    MEASUREMENT_SIGMA,
    VIDEO_FIT_STRIDE_S,
    WHITENESS_SUBSET_SIGMA_MAX_ML,
    THERMO_BREAK_WINDOW_S,
    THERMO_BREAK_DROP_C,
    WHITENESS_REPORT_KEYS,
    SERVER_SERIES_MIN_V_ML,
    OUTFLOW_PROBE_WETTING_S,
    OUTFLOW_SERIES_MIN_Q_MLPS,
    SERVER_ENERGY_CLOSURE_TOL_ML,
    OUTFLOW_TEMP_SERIES_IN_CHI2,
    SOLVER_COARSE,
    SOLVER_FINE,
    U_LIQUID_DRIPPER_PRIOR_W_M2K,
    U_LIQUID_DRIPPER_PRIOR_SIGMA_DEX,
    U_LIQUID_DRIPPER_BOUNDS_W_M2K,
    U_LIQUID_DRIPPER_FIXED_W_M2K,
    TAU_LAG_PRIOR_S,
    TAU_LAG_PRIOR_SIGMA_DEX,
    TAU_LAG_BOUNDS_S,
    TAU_LAG_FIXED_S,
    TAU_WET_BOUNDS_S,
    TAU_WET_INIT_S,
    SAT_REL_PERM_EXP_BOUNDS,
    SAT_REL_PERM_EXP_INIT,
    SAT_REL_PERM_EXP_PRIOR,
    SAT_REL_PERM_EXP_PRIOR_SIGMA_DEX,
    K_BOUNDS_M2,
    K_BETA_BOUNDS,
    LAMBDA_SERVER_BOUNDS,
    THERMAL_SINGLE_POINT_FIT_PARAMS,
    THERMAL_SERIES_FIT_PARAMS,
    LAMBDA_SERVER_SERIES_FIXED_PER_S,
    THERMAL_FIT_BOUNDS,
    THERMAL_FIT_SEEDS,
    CLIP_ACTIVE_FRACTION_MAX,
    CLIP_PENALTY_CHI2,
    STAGE_ACCEPT_DELTA_CHI2,
    HYD_LSQ_DIFF_STEP_DEX,
    HYD_LSQ_FTOL,
    HYD_LSQ_XTOL,
    HYD_LSQ_GTOL,
    HYD_LSQ_MAX_NFEV,
    STAGE7_V_OUT_TOLERANCE,
    EXTRACTION_FIT_PARAMS,
    EXTRACTION_FIT_PRIORS,
    DEFAULT_LIVE_PARAM_COUNT,
)
from .evaluation import (  # noqa: F401 - 舊入口共用同一 implementation
    residual_diagnostics,
    _stride_mask,
    server_energy_closure_c_eff_ml,
    _thermal_series_masks,
    prepare_measured_case as _prepare_measured_case,
    evaluate_case as _chi2_evaluate,
    _channel_unflagged,
    full_series_diagnostics,
    thermo_break_time_s,
    evaluate_measured_flow_fit,
    _case_provenance,
    thermal_series_summary,
)


def _lsq_nsim(res) -> int:
    """least_squares 的實際模擬次數：`nfev` 不含差分 Jacobian 的呼叫，需另加 njev·n。"""
    return int(res.nfev + (res.njev or 0) * res.x.size)


def fit_vessel_equivalent_ml(
    results: dict,
    final_cup_temp_C: float,
    ambient_temp_C: float,
) -> float:
    """
    由最終杯溫反推容器等效水體積。

    What: 反推出一個 `V_eq`，使 `T_mix = (V_cup*T_energy + V_eq*T_amb)/(V_cup+V_eq)`。
    Why:  單一終點溫度不足以識別濾杯內部冷卻係數，但足以識別「杯器吸熱量級」。
    """
    t = np.asarray(results["t"], dtype=float)
    q_out_mlps = np.asarray(results["q_out_mlps"], dtype=float)
    T_out_C = np.asarray(results["T_C"], dtype=float)
    dt = np.diff(t, prepend=t[0])
    cup_volume_ml = float(np.sum(q_out_mlps * dt))
    if cup_volume_ml <= 0:
        return 0.0

    T_energy_C = float(np.sum(q_out_mlps * T_out_C * dt) / cup_volume_ml)
    denominator = final_cup_temp_C - ambient_temp_C
    if denominator <= 1e-9:
        raise ValueError("最終杯溫必須高於環境溫度，否則無法反推容器熱容")

    vessel_equivalent_ml = cup_volume_ml * (T_energy_C - final_cup_temp_C) / denominator
    return max(vessel_equivalent_ml, 0.0)


def fit_brew_log_final_temp(
    csv_path: str | Path,
    params_init: V60Params | None = None,
    vessel_equivalent_ml: float | None = MEASURED_VESSEL_EQUIV_ML,
    verbose: bool = True,
) -> tuple[V60Params, PourProtocol, dict]:
    """
    以實測 CSV 擬合「可識別」的熱容參數。

    What:
      1. 從 CSV 重建注水協議
      2. 套用實測的粉量、粉層高度、水溫與烘焙度
      3. 用量測給定的分享壺等效水體積計算最終杯溫；
         若顯式傳入 `None`，才改用杯溫反推 `vessel_equivalent_ml`

    Why:
      玻璃壺質量與材質已足以估計容器熱容時，`vessel_equivalent_ml` 就是可量測量，
      不應再讓 optimizer 或反推流程吸收其他模型誤差。
    """
    rows, meta = load_brew_log_csv(csv_path)
    protocol = protocol_from_brew_log(rows)

    roast_map = {
        "light": RoastProfile.LIGHT,
        "medium": RoastProfile.MEDIUM,
        "dark": RoastProfile.DARK,
    }
    roast_key = meta["roast"].strip().lower()
    profile = roast_map.get(roast_key)
    if profile is None:
        raise ValueError(f"未知烘焙度：{meta['roast']}")

    if params_init is None:
        params_init = V60Params.for_roast(profile)
    else:
        params_init = V60Params.for_roast(profile, base=params_init)

    params_fit = dataclasses.replace(
        params_init,
        dose_g=_meta_float(meta, "dose_g"),
        h_bed=_meta_float(meta, "bed_height_cm", MEASURED_BED_HEIGHT_CM) / 100.0,
        T_brew=_meta_float(meta, "brew_temp_C") + 273.15,
        **_measured_setup_overrides(meta, flow_csv_path=csv_path),
    )

    t_end = 180.0
    sim = simulate_brew(params_fit, protocol, t_end=t_end, n_eval=3000)

    final_cup_temp_C = _meta_float(meta, "final_coffee_temp_C")
    ambient_temp_C = params_fit.T_amb - 273.15
    if vessel_equivalent_ml is None:
        vessel_equivalent_ml = fit_vessel_equivalent_ml(sim, final_cup_temp_C, ambient_temp_C)
    mixed_temp_C = mixed_cup_temperature_C(sim, ambient_temp_C, vessel_equivalent_ml)

    info = {
        "csv_path": str(csv_path),
        "roast": roast_key,
        "protocol": protocol,
        "sim_final": sim,
        "final_cup_temp_target_C": final_cup_temp_C,
        "ambient_temp_C": ambient_temp_C,
        "vessel_equivalent_ml": vessel_equivalent_ml,
        "mixed_cup_temp_C": mixed_temp_C,
        "cup_volume_ml": float(sim["v_out_ml"][-1]),
        "brew_time_s": float(sim["brew_time"]),
        "drain_time_s": float(sim["drain_time"]),
        "T_out_end_C": float(sim["T_C"][-1]),
        "h_bed_cm": float(params_fit.h_bed * 100.0),
        "rho_bulk_dry_g_ml": float(params_fit.rho_bulk_dry_g_ml),
    }

    if verbose:
        print("=== 實測沖煮紀錄擬合 ===")
        print(f"  CSV               : {csv_path}")
        print(f"  Roast             : {roast_key}")
        print(f"  Dose              : {params_fit.dose_g:.1f} g")
        print(f"  Bed height        : {params_fit.h_bed*100:.1f} cm")
        print(f"  Dry bulk density  : {params_fit.rho_bulk_dry_g_ml:.3f} g/mL")
        print(f"  Brew temperature  : {params_fit.T_brew-273.15:.1f} °C")
        print(f"  Final cup target  : {final_cup_temp_C:.1f} °C")
        print(f"  Vessel equiv.     : {vessel_equivalent_ml:.1f} mL")
        print(f"  Predicted cup temp: {mixed_temp_C:.1f} °C")
        print(f"  Cup volume        : {sim['v_out_ml'][-1]:.1f} mL")
        print(f"  Brew / drain      : {sim['brew_time']:.1f} s / {sim['drain_time']:.1f} s")

    return params_fit, protocol, info


def save_fit_summary_csv(output_path: str | Path, info: dict) -> None:
    """
    將擬合摘要寫入 CSV。

    What: 以單列表格輸出此次擬合的核心結果。
    Why:  方便後續做版本比對、繪圖、或與其他實測批次拼接分析。
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "csv_path",
        "roast",
        "brew_time_s",
        "drain_time_s",
        "cup_volume_ml",
        "ambient_temp_C",
        "final_cup_temp_target_C",
        "mixed_cup_temp_C",
        "vessel_equivalent_ml",
        "h_bed_cm",
        "rho_bulk_dry_g_ml",
        "T_out_end_C",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerow({k: info[k] for k in fieldnames})


def _read_thermal_only_carry(summary_path: str | Path) -> dict:
    """
    讀回 thermal-only 重擬要固定的水力 / 萃取狀態（`fit_k_kbeta_from_flow_profile`
    的 `thermal_only_from_summary` 模式專用）。

    What: 回傳 `params`（要套到 V60Params 的欄位）、`k_beta_prior_psd`、
          `pref_live` / `ext_live`（那一次 fit 是否接受 stage 4 / 7）與
          `stage7_skipped_reason`。
    Why:  固定的參數值與「它們當初是不是自由度」必須來自**同一份** summary，
          否則 dof 會和參數值脫鉤。缺欄一律 raise（Fail Fast）：thermal-only
          模式的前提就是 summary 完整記錄了上一次 fit，缺欄代表前提不成立。
    """
    path = Path(summary_path)
    with path.open("r", encoding="utf-8", newline="") as f:
        row = next(csv.DictReader(f))

    def _req(key: str) -> float:
        raw = str(row.get(key, "") or "").strip()
        if not raw:
            raise ValueError(f"thermal-only 重擬需要 summary 欄位 `{key}`：{path}")
        return float(raw)

    live = [x for x in str(row.get("fit_live_param_names", "") or "").split(";") if x]
    for name in ("k", "sat_rel_perm_exp"):
        if name not in live:
            raise ValueError(f"summary 的 fit_live_param_names 缺 `{name}`，不是 F6b 之後的 fit：{path}")
    params = {
        "k": _req("k_fit"),
        "sat_rel_perm_exp": _req("sat_rel_perm_exp_fit"),
        "tau_wet_s": _req("tau_wet_s_fit"),
        "pref_flow_coeff": _req("pref_flow_coeff_fit"),
        "pref_flow_open_rate": _req("pref_flow_open_rate_fit"),
        "pref_flow_tau_decay": _req("pref_flow_tau_decay_fit"),
    }
    names = [x for x in str(row.get("extraction_fit_param_names", "") or "").split(";") if x]
    values = [x for x in str(row.get("extraction_fit_param_values", "") or "").split(";") if x]
    if len(names) != len(values):
        raise ValueError(f"summary 的萃取參數名與值個數不一致：{names} vs {values}")
    params.update({n: float(v) for n, v in zip(names, values)})
    if abs(_req("tau_lag_s") - TAU_LAG_FIXED_S) > 1e-12:
        raise ValueError(f"summary 的 tau_lag_s 不等於 TAU_LAG_FIXED_S={TAU_LAG_FIXED_S}：{path}")
    return {
        "params": params,
        "k_beta_prior_psd": _req("k_beta_prior_psd"),
        "pref_live": "pref_flow_coeff" in live,
        "ext_live": any(n in live for n, *_ in EXTRACTION_FIT_PARAMS),
        "stage7_skipped_reason": str(row.get("stage7_skipped_reason", "") or ""),
        "summary_path": str(path),
    }


def _cache_key_value(x: float) -> float:
    """
    cache key 用的相對精度 round（10 位有效數字）。

    Why: 舊版用 `round(k, 15)` 這類**絕對**位數，對 `k ~ 1e-10` 等於保留 5 位
         有效數字（Powell 在 1e-15 的步長上全部撞同一個 key），對
         `k_beta ~ 2e3` 又等於保留 12 位（幾乎不命中）。同一份 cache 在不同
         量級的參數上行為完全相反。改成相對精度後，所有參數一致。
    """
    return float(f"{float(x):.10e}")


def _scalar_metrics(res: dict) -> dict:
    """
    從 χ² 評估結果剝掉時序陣列，只留純量。

    Why: 舊 loss cache 把整個 `sim` 存進 dict（~0.8 MB/entry），一次 fit 數百個
         entry 就是數百 MB，而 optimizer 只需要一個純量。
    """
    drop = {
        "sim", "obs_layer", "v_residual_ml", "retention_residual_ml",
        "v_pred_obs_ml", "q_pred_obs_mlps", "retention_pred_obs_ml",
        "server_series_residual_C", "outflow_series_residual_C",
    }
    return {k: v for k, v in res.items() if k not in drop}


def profile_ci(
    params_fit: V60Params,
    csv_path: str | Path,
    name: str,
    grid: np.ndarray,
    *,
    tau_lag_s: float,
    vessel_equivalent_ml: float | None = MEASURED_VESSEL_EQUIV_ML,
    reduced_chi2: float | None = None,
    k_beta_prior_psd: float | None = None,
    solver: dict | None = None,
    n_fit_params: int = DEFAULT_LIVE_PARAM_COUNT,
    case: dict | None = None,
) -> dict:
    """
    以 Δχ² 門檻給單一參數的 95% 區間。

    What:
        沿 `grid` 掃描 `name`（`"tau_lag_s"` 或任一 `V60Params` 欄位），
        取 Δχ² = 3.84 × max(reduced_chi2, 1) 的交點作為區間端點（線性插補）。

    Why 要乘 `max(reduced_chi2, 1)`：
        標準 Δχ² = 3.84 只在「σ 設定正確且模型無結構誤差」時成立。本模型的
        reduced χ² 目前遠大於 1（殘差自相關 0.914 → 結構誤差），此時直接用
        3.84 會給出荒謬地窄的 CI。乘上 reduced χ² 是標準的 **σ 誤設修正**
        （等價於把 σ 整體放大 √(reduced χ²)），讓 CI 反映「模型與資料的實際
        不一致程度」，而不是假裝 σ 是對的。

    **這是 conditional slice，不是嚴格的 profile likelihood**：掃描某個參數時
    其餘參數凍結在 `params_fit`，沒有重新最佳化。因此回傳的區間是**下界**
    （真 profile CI 只會更寬，不會更窄）。`mode` 欄明確標記這件事。
    嚴格 profile 需要每個格點各跑一次 Powell（成本 ×7×maxiter），在 F6 的
    refit 預算下不划算；若日後要做，把重新最佳化插進迴圈即可。
    """
    case = _prepare_measured_case(csv_path) if case is None else case
    solver_cfg = dict(SOLVER_FINE if solver is None else solver)
    grid = np.asarray(grid, dtype=float)

    chi2_vals = np.full(grid.size, np.nan)
    reduced_vals = np.full(grid.size, np.nan)
    for i, val in enumerate(grid):
        if name == "tau_lag_s":
            p_try, tau_try = params_fit, float(val)
        else:
            p_try, tau_try = dataclasses.replace(params_fit, **{name: float(val)}), float(tau_lag_s)
        res = _chi2_evaluate(
            case, p_try, tau_try,
            vessel_equivalent_ml=vessel_equivalent_ml,
            solver=solver_cfg,
            k_beta_prior_psd=k_beta_prior_psd,
            n_fit_params=n_fit_params,
            keep_sim=False,
        )
        chi2_vals[i] = res["chi2"]
        reduced_vals[i] = res["reduced_chi2"]

    i_min = int(np.nanargmin(chi2_vals))
    chi2_min = float(chi2_vals[i_min])
    # 未指定時，取 χ² 最小那一點的 reduced χ² 作為 σ 誤設修正係數
    # （不用「格點恰等於 fitted 值」去比對浮點數——那在 grid 稍有偏移時會靜默
    #   退回 corr = 1，給出過窄的 CI）。
    if reduced_chi2 is None:
        reduced_chi2 = float(reduced_vals[i_min])
    threshold = 3.84 * max(float(reduced_chi2), 1.0)

    def _cross(idx_range) -> float | None:
        """在給定方向上找 chi2 = chi2_min + threshold 的第一個交點。"""
        prev_i = i_min
        for i in idx_range:
            if not np.isfinite(chi2_vals[i]):
                return None
            if chi2_vals[i] - chi2_min >= threshold:
                y0, y1 = chi2_vals[prev_i] - chi2_min, chi2_vals[i] - chi2_min
                if abs(y1 - y0) < 1e-12:
                    return float(grid[i])
                frac = (threshold - y0) / (y1 - y0)
                return float(grid[prev_i] + frac * (grid[i] - grid[prev_i]))
            prev_i = i
        return None

    ci_lo = _cross(range(i_min - 1, -1, -1))
    ci_hi = _cross(range(i_min + 1, grid.size))
    return {
        "param": name,
        "mode": "conditional",           # 非嚴格 profile；見 docstring
        "grid": grid,
        "chi2": chi2_vals,
        "chi2_min": chi2_min,
        "value_at_min": float(grid[i_min]),
        "reduced_chi2": float(reduced_chi2),
        "delta_chi2_threshold": float(threshold),
        "ci_lo": ci_lo,
        "ci_hi": ci_hi,
    }


def default_ci_grid(center: float, n: int = 7, span: float = 2.0) -> np.ndarray:
    """以 `center` 為中心、log 對稱的 n 點格點（預設 0.5× ~ 2×）。"""
    return float(center) * np.geomspace(1.0 / span, span, n)


def fit_k_kbeta_from_flow_profile(
    csv_path: str | Path,
    params_init: V60Params | None = None,
    min_pour_ml: float = 1.0,
    weights: dict | None = None,
    vessel_equivalent_ml: float | None = MEASURED_VESSEL_EQUIV_ML,
    tau_lag_init_s: float = 1.0,
    tau_wet_init_s: float = TAU_WET_INIT_S,
    fit_preferential_flow: bool = False,
    pref_open_rate_fixed: float = DEFAULT_PREF_FLOW_OPEN_RATE_FIXED,
    pref_tau_decay_fixed: float = DEFAULT_PREF_FLOW_TAU_DECAY_FIXED,
    fit_server_cooling: bool = True,
    fit_liquid_dripper_lambda: bool = True,
    compute_ci: bool = True,
    verbose: bool = True,
    thermal_only_from_summary: str | Path | None = None,
) -> tuple[V60Params, dict]:
    """
    以 σ 正規化 χ² 為目標，分階段擬合水力 / 熱 / 萃取 closure。

    What:
      stage 1  (log k, log sat_rel_perm_exp, log tau_wet_s) 3D least_squares（各 stage 共用 `_stage_lsq`）
      stage 2  同上，從 stage 1 的解再收斂一次（不同起點 → 確認 basin）
      stage 4  （選用）`pref_flow_coeff`
      stage 5  熱端單一自由度（F11 起依熱觀測型態分配；舊 stage 6 已不存在）：
               有分享壺溫時序的影片 case 擬 `log U_liquid_dripper_W_m2K`、
               `lambda_server_ambient` 凍結 3.7e-4；單點杯溫 case 擬
               `log lambda_server_ambient`、U 凍結為 `U_LIQUID_DRIPPER_FIXED_W_M2K`
      stage 7  由 `EXTRACTION_FIT_PARAMS` 驅動的萃取端校準
      final    以 `SOLVER_FINE` 重算一次；`compute_ci=True` 時再跑 conditional CI

    `thermal_only_from_summary`（F6d）：
      給定一份既有 flow-fit summary 時，**只跑 stage 5**。水力（k、sat_rel_perm_exp、
      tau_wet_s、pref flow）與萃取（`EXTRACTION_FIT_PARAMS`）一律從該 summary
      讀回並固定，stage 1/2/4/7 不執行；這些參數仍計入 live 集合與 dof
      （它們是那一次 fit 的自由度，不因本次沒動而消失）。`params_init` 在此模式
      下被忽略。用途：熱端 closure 改動、水力與萃取沒變時，不必為了熱端重跑
      ~1 小時的 multi-start。summary 會記 `refit_scope = thermal_only` 與來源路徑。

    Why（相對舊流程的結構變更）：
      1. **F6b 自由度重配**：stage 1/2 的 live 集合由 `(k, k_beta, tau_lag, tau_wet)`
         改為 `(k, sat_rel_perm_exp, tau_wet)`。依據是 F6 §6.1 的 identifiability：
         `k_beta`（span 6.83 / 9.38）與 `tau_lag`（1.32 / 3.06）判定 **weak**，
         `sat_rel_perm_exp`（17.84 / 62.36）判定 **hard** 卻被凍結在 3.0。
         擬合兩個資料分不出來的參數、同時凍結一個資料分得出來的參數，是自由度
         與資訊量的直接錯配。重配後：
           - `k_beta` 凍結為該 case 的 PSD prior（Class B，`k_beta_prior_from_psd()`）
           - `tau_lag` 凍結為 `TAU_LAG_FIXED_S`（Class B 幾何常數）
           - `sat_rel_perm_exp` 開放（Class C，弱 prior 中心 3.0、σ 0.20 dex）
         live 參數總數不變（dof 反而 +1，因為凍結兩個只開放一個）。
      2. **熱端**：F2 起以物理熱導 `U_liquid_dripper_W_m2K` 取代
         `lambda_liquid_dripper`（DEPRECATED）；F6d 起單點杯溫 case 的 U 凍結在
         prior 中心（單點杯溫不識別 U），stage 5 只擬 λ_server。F11 起分享壺溫時序
         進 χ² 的影片 case 改擬 U、凍結 λ_server（時序下 U–λ 為 ridge，只撐得起
         一個熱端自由度）。
      3. **所有 stage 的接受條件統一為 Δχ² ≤ −1.0 且 clip flag 未觸發**。
         舊版三種尺度的 volume guard（+0.15 mL / +0.20 mL / +0.5 pt）與零餘裕
         的嚴格 `<` 已刪除——它們在不同 case 上代表不同嚴格程度，且其中兩個
         還跨 coarse/fine 比較。F6c 起 coarse 與 fine 的誤差控制相同、只差
         輸出網格密度，跨 mode 比較的殘差已降到 χ² 的 1.5 以內（見
         `SOLVER_COARSE` 的 Why），但「同一個門檻用同一個 solver 量」仍是
         這裡的規則。
      4. **stage 7 加水力自洽前置條件**：`|V_out_model − V_out_obs| / V_out_obs`
         > 5% 時直接跳過並記 `stage7_skipped_reason`，避免萃取參數吸收水力誤差。
      5. **`max_EY` 移出 fit**，凍結為 roast prior（AGENTS.md §4.D）。

    `weights` 參數已停用（保留簽名），χ² 權重由 `MEASUREMENT_SIGMA` 決定。
    """
    if weights is not None:
        warnings.warn(
            "fit_k_kbeta_from_flow_profile(weights=...) 已停用：loss 改為 σ 正規化 χ²。",
            DeprecationWarning,
            stacklevel=2,
        )
    case = _prepare_measured_case(csv_path)
    meta = case["meta"]
    t_obs = case["t_obs"]
    v_out_obs = case["v_out_obs"]
    fit_mask = case["fit_mask"]
    final_cup_temp_C = case["final_cup_temp_C"]
    final_tds_gl_obs = case["final_tds_gl"]
    stop_flow_time_s = case["stop_flow_time_s"]
    protocol = case["protocol"]

    roast_map = {
        "light": RoastProfile.LIGHT,
        "medium": RoastProfile.MEDIUM,
        "dark": RoastProfile.DARK,
    }
    roast_key = meta["roast"].strip().lower()
    profile = roast_map.get(roast_key)
    if profile is None:
        raise ValueError(f"未知烘焙度：{meta['roast']}")

    # thermal-only 模式：水力 / 萃取狀態從 summary 讀回，`params_init` 被忽略。
    carry = _read_thermal_only_carry(thermal_only_from_summary) \
        if thermal_only_from_summary is not None else None
    if carry is not None:
        params_init = V60Params(**carry["params"])
        tau_wet_init_s = float(carry["params"]["tau_wet_s"])

    if params_init is None:
        params_init = V60Params.for_roast(profile)
    else:
        params_init = V60Params.for_roast(profile, base=params_init)

    params_base = dataclasses.replace(
        params_init,
        # F6d：U 凍結（見 U_LIQUID_DRIPPER_FIXED_W_M2K）。顯式寫在這裡而不是依賴
        # V60Params 預設值：起點（LHS / sibling / 呼叫端）帶著別的 U 進來時也不會漏網。
        U_liquid_dripper_W_m2K=float(U_LIQUID_DRIPPER_FIXED_W_M2K),
        dose_g=_meta_float(meta, "dose_g"),
        h_bed=_meta_float(meta, "bed_height_cm", MEASURED_BED_HEIGHT_CM) / 100.0,
        T_brew=_meta_float(meta, "brew_temp_C") + 273.15,
        **_measured_setup_overrides(meta, flow_csv_path=csv_path),
    )
    # F11：有分享壺溫時序的 case，λ_server 凍結為物理估計（只擬 U；見 THERMAL_SERIES_FIT_PARAMS）。
    if case["server_series_t"].size > 0 and "lambda_server_ambient" not in THERMAL_SERIES_FIT_PARAMS:
        params_base = dataclasses.replace(
            params_base, lambda_server_ambient=float(LAMBDA_SERVER_SERIES_FIXED_PER_S))
    # PSD prior anchor 在 fit 開始時**凍結**並寫進 summary。
    # Why: 舊版 fit 時取 `params_base.k_beta_prior_psd`、reload 時取
    #      `params_fit.k_beta_prior_psd`；後者的 `k_beta` 已被 fit 改過，
    #      於是同一個 case 在 fit 與 reload 兩條路徑上的 prior 中心不同（AUD-6）。
    k_beta_prior_frozen = float(getattr(params_base, "k_beta_prior_psd", params_base.k_beta))

    # ── F6b：k_beta 與 tau_lag 退出 fit，凍結為 Class B 值 ────────────────────
    # `k_beta` 直接設成該 case 自己 PSD 算出的 prior 中心。這同時讓 χ² 的
    # `k_beta_psd` prior 項恆等於 0（見 `_chi2_evaluate`），因此重配不會靠
    # 一個殘留的常數項改變 stage 之間的 Δχ² 比較。
    params_base = dataclasses.replace(params_base, k_beta=k_beta_prior_frozen)
    if carry is not None and not np.isclose(k_beta_prior_frozen, carry["k_beta_prior_psd"], rtol=1e-9):
        # PSD（或其縮放）自那一次 fit 後變了 → 讀回的水力參數不再是這個模型的解。
        raise ValueError(
            f"thermal-only：PSD prior {k_beta_prior_frozen:.6g} ≠ summary 的 "
            f"{carry['k_beta_prior_psd']:.6g}；水力狀態已過期，必須完整重擬")
    if tau_lag_init_s != TAU_LAG_FIXED_S and verbose:
        print(f"  [F6b] tau_lag 已凍結為 {TAU_LAG_FIXED_S} s（Class B 幾何常數）；"
              f"忽略傳入的 tau_lag_init_s={tau_lag_init_s}")
    tau_lag_fixed = float(TAU_LAG_FIXED_S)

    if vessel_equivalent_ml is None and final_cup_temp_C is not None:
        sim_ref = simulate_brew(
            params_base, protocol, t_end=case["t_end"], **SOLVER_COARSE
        )
        obs_ref = apply_outflow_lag(sim_ref, tau_lag_fixed, ambient_temp_C=params_base.T_amb - 273.15)
        vessel_equivalent_ml = fit_vessel_equivalent_ml(
            {**sim_ref, "q_out_mlps": obs_ref["q_cup_mlps"], "T_C": obs_ref["T_cup_C"]},
            final_cup_temp_C=final_cup_temp_C,
            ambient_temp_C=params_base.T_amb - 273.15,
        )

    loss_cache: dict[tuple, dict] = {}

    def _evaluate(params_try: V60Params, tau_try: float, *, coarse: bool = True,
                  keep_sim: bool = False) -> dict:
        """統一入口：coarse 走 cache（只存純量），fine 一律重算。"""
        if coarse and not keep_sim:
            key = tuple(_cache_key_value(v) for v in (
                params_try.k, params_try.k_beta, tau_try,
                getattr(params_try, "pref_flow_coeff", 0.0),
                getattr(params_try, "pref_flow_open_rate", 0.0),
                getattr(params_try, "pref_flow_tau_decay", 0.0),
                getattr(params_try, "lambda_server_ambient", 0.0),
                getattr(params_try, "U_liquid_dripper_W_m2K", 0.0) or 0.0,
                getattr(params_try, "tau_wet_s", 0.0) or 0.0,
                # F6b：`sat_rel_perm_exp` 成為 live 參數後**必須**進 cache key，
                # 否則 Powell 沿該方向的每一步都會命中同一筆 cache 而拿到舊 χ²。
                getattr(params_try, "sat_rel_perm_exp", 0.0) or 0.0,
                *[getattr(params_try, n, 0.0) for n, *_ in EXTRACTION_FIT_PARAMS],
            ))
            hit = loss_cache.get(key)
            if hit is not None:
                return hit
        res = _chi2_evaluate(
            case, params_try, tau_try,
            vessel_equivalent_ml=vessel_equivalent_ml,
            solver=SOLVER_COARSE if coarse else SOLVER_FINE,
            k_beta_prior_psd=k_beta_prior_frozen,
            n_fit_params=DEFAULT_LIVE_PARAM_COUNT,
            keep_sim=keep_sim,
        )
        if coarse and not keep_sim:
            res = _scalar_metrics(res)
            loss_cache[key] = res
        return res

    def _accept(new: dict, base: dict, key: str = "chi2") -> bool:
        """stage 接受條件：Δχ²（該 stage 的目標，預設總 χ²）≤ −1.0 且未觸發 clip flag。"""
        return (new[key] - base[key]) <= STAGE_ACCEPT_DELTA_CHI2 and not new["clip_flag"]

    # ── 監控 timer ───────────────────────────────────────────────────────────
    stage_timings: list[dict] = []
    fit_t0_wall = time.perf_counter()
    fit_t0_proc = time.process_time()

    def _stage_start():
        return time.perf_counter(), time.process_time()

    def _stage_end(name: str, t0: tuple[float, float], nfev: int | None = None):
        wall = time.perf_counter() - t0[0]
        proc = time.process_time() - t0[1]
        stage_timings.append({
            "stage": name,
            "wall_s": float(wall),
            "process_s": float(proc),
            "wall_over_proc": float(wall / max(proc, 1e-9)),
            "nfev": int(nfev) if nfev is not None else None,
        })
        if verbose:
            nfev_str = f", nfev={nfev}" if nfev is not None else ""
            scale = wall / max(proc, 1e-9)
            stall = " [stall]" if scale > 1.5 else ""
            print(f"  [timer] {name}: wall={wall:.1f}s proc={proc:.1f}s ratio={scale:.2f}{nfev_str}{stall}")

    # ── Stage 1/2：(log k, log sat_rel_perm_exp, log tau_wet_s) 3D least_squares ──
    # 收斂由 stage 2 從 stage 1 的解重啟一次、比較兩者 Δχ² < 0.05 確認
    # （least_squares 的 ftol 是相對 cost 的容差，單一 tolerance 無法表達絕對語意）。
    # tau_wet_s（F2b）只有在 params 帶這個欄位時才進 fit（用 hasattr 防呆）。
    fit_tau_wet = hasattr(params_base, "tau_wet_s")
    hyd_bounds = [
        (np.log10(K_BOUNDS_M2[0]), np.log10(K_BOUNDS_M2[1])),
        (np.log10(SAT_REL_PERM_EXP_BOUNDS[0]), np.log10(SAT_REL_PERM_EXP_BOUNDS[1])),
    ]
    if fit_tau_wet:
        hyd_bounds.append((np.log10(TAU_WET_BOUNDS_S[0]), np.log10(TAU_WET_BOUNDS_S[1])))

    def _hyd_params(log_x: np.ndarray) -> tuple[V60Params, float]:
        kw = {"k": 10.0 ** log_x[0], "sat_rel_perm_exp": float(10.0 ** log_x[1])}
        if fit_tau_wet:
            kw["tau_wet_s"] = float(10.0 ** log_x[2])
        return dataclasses.replace(params_base, **kw), tau_lag_fixed

    def _hyd_resid(log_x: np.ndarray) -> np.ndarray:
        p, tau = _hyd_params(log_x)
        return np.asarray(_evaluate(p, tau, coarse=True)["hydraulic_residuals"], dtype=float)

    hyd_lo = np.array([b[0] for b in hyd_bounds], dtype=float)
    hyd_hi = np.array([b[1] for b in hyd_bounds], dtype=float)

    def _stage_lsq(resid_fn, x_start, lo, hi, step=None):
        """
        各 stage 共用的 trust-region reflective 最小平方（帶 bounds）。

        What: 最小化 Σ r²（`resid_fn` 回傳帶號殘差，Σ r² ≡ 該 stage 的 χ² 目標），
              Jacobian 以前向差分估計；回傳物件另帶 `chi2 = Σ r²`。
        Why:  χ² 是加權殘差平方和，Gauss-Newton 型方法每次迭代只需 (n+1) 次模擬；
              Powell 不用殘差結構，canonical 單起點 stage 1 實測 1227 次模擬（EXP-20261005-HYD-LSQ）。
              `step`：各分量的絕對差分步長；預設 `HYD_LSQ_DIFF_STEP_DEX`（log10 參數），
              遠大於分段積分後 χ² 的路徑噪音（~1e-8，F13-C），又遠小於參數 CI 寬度（~0.01–0.3 dex）。
        """
        lo = np.asarray(lo, dtype=float)
        hi = np.asarray(hi, dtype=float)
        x_start = np.clip(np.asarray(x_start, dtype=float), lo, hi)
        step = np.full(x_start.size, HYD_LSQ_DIFF_STEP_DEX) if step is None else np.asarray(step, dtype=float)
        # scipy 的差分步長為 diff_step·max(1, |x|)；除回去使絕對步長恆為 `step`
        res = least_squares(
            resid_fn, x_start, bounds=(lo, hi), method="trf",
            diff_step=step / np.maximum(1.0, np.abs(x_start)), x_scale=1.0,
            ftol=HYD_LSQ_FTOL, xtol=HYD_LSQ_XTOL, gtol=HYD_LSQ_GTOL, max_nfev=HYD_LSQ_MAX_NFEV,
        )
        res.chi2 = float(2.0 * res.cost)   # least_squares 的 cost = ½ Σ r²
        return res

    def _hyd_lsq(x_start: np.ndarray):
        """水力 stage 1/2：在 (log k, log n, log tau_wet) 上最小化 `chi2_hydraulic`。"""
        return _stage_lsq(_hyd_resid, x_start, hyd_lo, hyd_hi)

    x0 = [
        np.log10(np.clip(params_base.k, *K_BOUNDS_M2)),
        np.log10(np.clip(getattr(params_base, "sat_rel_perm_exp", SAT_REL_PERM_EXP_INIT),
                         *SAT_REL_PERM_EXP_BOUNDS)),
    ]
    if fit_tau_wet:
        x0.append(np.log10(np.clip(tau_wet_init_s, *TAU_WET_BOUNDS_S)))
    x0 = np.array(x0, dtype=float)

    if carry is None:
        t0 = _stage_start()
        res_stage1 = _hyd_lsq(x0)
        _stage_end("stage1_hydraulic", t0, nfev=_lsq_nsim(res_stage1))
        chi2_stage1 = res_stage1.chi2

        # stage 2：從 stage 1 的解重啟一次，確認已在極小值（重新估 Jacobian、信賴域重設）
        t0 = _stage_start()
        res_stage2 = _hyd_lsq(res_stage1.x)
        _stage_end("stage2_hydraulic", t0, nfev=_lsq_nsim(res_stage2))
        res_hyd = res_stage1 if chi2_stage1 <= res_stage2.chi2 else res_stage2
        hyd_converged = bool(abs(chi2_stage1 - res_stage2.chi2) < 0.05)
        if verbose and not hyd_converged:
            print(f"  [stage2] 未達 Δχ² < 0.05（stage1 {chi2_stage1:.3f} → "
                  f"stage2 {res_stage2.chi2:.3f}；採用 χ² 較低者）")

        params_fit, tau_lag_fit = _hyd_params(np.asarray(res_hyd.x, dtype=float))
    else:
        # thermal-only：水力參數固定在 summary 值；stage 1/2 不執行，收斂性無從判定。
        res_stage1 = res_stage2 = None
        hyd_converged = None
        params_fit, tau_lag_fit = params_base, tau_lag_fixed
    res_stage4 = None
    res_stage5 = None
    res_stage7 = None
    stage7_skipped_reason = ""

    # ── Stage 4：preferential flow（選用；thermal-only 模式沿用 summary）────────
    if fit_preferential_flow and carry is None:
        t0 = _stage_start()
        pref_off = _evaluate(params_fit, tau_lag_fit, coarse=True)

        def _pref_resid(log_x: np.ndarray) -> np.ndarray:
            p = dataclasses.replace(
                params_fit,
                pref_flow_coeff=float(10.0 ** log_x[0]),
                pref_flow_open_rate=float(pref_open_rate_fixed),
                pref_flow_tau_decay=float(pref_tau_decay_fixed),
            )
            return np.asarray(_evaluate(p, tau_lag_fit, coarse=True)["hydraulic_residuals"], dtype=float)

        res_pref = _stage_lsq(_pref_resid, [np.log10(5.0e-5)], [np.log10(5.0e-6)], [np.log10(5.0e-4)])
        params_pref = dataclasses.replace(
            params_fit,
            pref_flow_coeff=float(10.0 ** res_pref.x[0]),
            pref_flow_open_rate=float(pref_open_rate_fixed),
            pref_flow_tau_decay=float(pref_tau_decay_fixed),
        )
        pref_new = _evaluate(params_pref, tau_lag_fit, coarse=True)
        if _accept(pref_new, pref_off, key="chi2_hydraulic"):
            params_fit = params_pref
            res_stage4 = res_pref
        if verbose:
            print(f"  [stage4] Δχ²_hyd={pref_new['chi2_hydraulic'] - pref_off['chi2_hydraulic']:+.2f} "
                  f"→ {'accept' if res_stage4 is not None else 'reject'}")
        _stage_end("stage4_pref", t0, nfev=_lsq_nsim(res_pref))

    # ── Stage 5：熱端（F11：自由度依觀測而定）──────────────────────────────
    # What: 只有單點杯溫（紀錄表 case）→ 1D `lambda_server_ambient`（F6d 行為，逐位元不變）；
    #       有分享壺溫時序（影片 case）→ `THERMAL_SERIES_FIT_PARAMS`（log 空間聯擬）。
    #       seed 網格取各參數 `THERMAL_FIT_SEEDS` 的笛卡兒積，least_squares 從最佳 seed 出發。
    # Why:  F6d：一個終點杯溫只撐得起一個熱端自由度（U 的 CI None/None）。F11 的時序
    #       identifiability（canonical，時序 loss）決定哪些參數可進 fit，見
    #       `THERMAL_SERIES_FIT_PARAMS` 的 Why。
    thermal_names = (THERMAL_SERIES_FIT_PARAMS if case["server_series_t"].size > 0
                     else THERMAL_SINGLE_POINT_FIT_PARAMS)
    has_thermal_obs = final_cup_temp_C is not None or case["server_series_t"].size > 0
    if fit_server_cooling and has_thermal_obs and vessel_equivalent_ml is not None:
        t0 = _stage_start()
        thermal_off = _evaluate(params_fit, tau_lag_fit, coarse=True)
        th_bounds = [THERMAL_FIT_BOUNDS[n] for n in thermal_names]

        def _thermal_params(log_x) -> V60Params:
            vals = np.atleast_1d(log_x)
            return dataclasses.replace(
                params_fit, **{n: float(10.0 ** vals[j]) for j, n in enumerate(thermal_names)})

        def _thermal_resid(log_x: np.ndarray) -> np.ndarray:
            return np.asarray(_evaluate(_thermal_params(log_x), tau_lag_fit, coarse=True)["residuals"], dtype=float)

        # seed 只決定起點量級；接受與否由 Δχ² 統一把關。
        seed_vals, seed_chi2 = None, float("inf")
        for combo in itertools.product(*(THERMAL_FIT_SEEDS[n] for n in thermal_names)):
            c = float(_evaluate(
                dataclasses.replace(params_fit, **{n: float(v) for n, v in zip(thermal_names, combo)}),
                tau_lag_fit, coarse=True)["chi2"])
            if c < seed_chi2:
                seed_chi2, seed_vals = c, combo

        x0_thermal = np.array([np.log10(np.clip(v, *bd)) for v, bd in zip(seed_vals, th_bounds)])
        res_thermal = _stage_lsq(
            _thermal_resid, x0_thermal,
            [np.log10(lo) for lo, _ in th_bounds], [np.log10(hi) for _, hi in th_bounds],
        )

        # ── 候選點擇優（F6 修正，取代「只看 Powell 回傳點」）────────────────
        # What: 在 {seed 網格最佳點, optimizer 回傳點} 之中取 χ² 最低者，
        #       再交給統一的 Δχ² 守門（對照 stage 進入點）。
        # Why:  實測（F6 task 1，kinu29 4:11 的 4D 參考解）scipy 的 bounded Powell
        #       在 nit=1、status=0「成功收斂」的情況下回傳了比自己起點**高 3.10**
        #       的點（res.fun 與 f(res.x) 一致，因此不是 res.fun 的 wart，
        #       而是它真的回傳了較差的點）。同時 stage 進入點的 λ_server = 0
        #       落在搜尋區間 [1e-5, 1e-2] 之外，於是「Powell 結果 vs 進入點」
        #       比較的是 optimizer 從來沒有機會比較的兩個點——這正是 F4 §6.6.1
        #       記錄的 Δχ² = +19.30 的來源。取候選最小值後，這一步在結構上
        #       不可能讓 χ² 上升。
        cand: list[tuple[str, V60Params, dict]] = []
        for tag, lx in (("seed", x0_thermal), ("lsq", np.asarray(res_thermal.x, dtype=float))):
            pp = _thermal_params(lx)
            cand.append((tag, pp, _evaluate(pp, tau_lag_fit, coarse=True)))
        best_tag, params_thermal, thermal_new = min(cand, key=lambda c: c[2]["chi2"])
        if _accept(thermal_new, thermal_off):
            params_fit = params_thermal
            res_stage5 = res_thermal
        if verbose:
            u_tag = "" if "U_liquid_dripper_W_m2K" in thermal_names else " (fixed)"
            print(f"  [stage5] live {','.join(thermal_names)}: "
                  f"U={params_thermal.U_liquid_dripper_W_m2K:.1f} W/m²K{u_tag}, "
                  f"λ_srv={params_thermal.lambda_server_ambient:.2e} (from {best_tag}; "
                  f"lsq Δ vs seed = {cand[1][2]['chi2'] - cand[0][2]['chi2']:+.2f}), "
                  f"Δχ²={thermal_new['chi2'] - thermal_off['chi2']:+.2f} "
                  f"→ {'accept' if res_stage5 is not None else 'reject'}")
        _stage_end("stage5_thermal", t0, nfev=_lsq_nsim(res_thermal))

    # ── Stage 7：萃取（由 EXTRACTION_FIT_PARAMS 驅動）────────────────────────
    # 三道前置條件，任何一道不過就跳過並記錄原因（不靜默略過）：
    #   1. 有量測 TDS（沒有就沒有可擬的觀測）
    #   2. 表上的參數確實存在於目前的 V60Params（跨 slice 介面的過渡期防呆）
    #   3. 水力自洽：V_out 沒對上時，萃取端不得替水力誤差背書
    stage7_specs = [sp for sp in EXTRACTION_FIT_PARAMS if hasattr(params_fit, sp[0])]
    if carry is not None:
        # thermal-only：萃取參數沿用 summary；原因欄照抄那一次 fit 的判定。
        stage7_skipped_reason = carry["stage7_skipped_reason"]
    elif final_tds_gl_obs is None:
        stage7_skipped_reason = "no_measured_tds"
    elif not EXTRACTION_FIT_PARAMS:
        stage7_skipped_reason = "no_extraction_fit_params"
    elif not stage7_specs:
        stage7_skipped_reason = "extraction_params_not_in_model"
    else:
        t0 = _stage_start()
        ext_off = _evaluate(params_fit, tau_lag_fit, coarse=True, keep_sim=True)
        v_out_model_end = float(np.interp(
            case["t_final_obs_s"],
            np.asarray(ext_off["sim"]["t"], dtype=float),
            np.asarray(ext_off["obs_layer"]["v_cup_ml"], dtype=float),
        ))
        v_out_obs_end = case["v_out_final_obs_ml"]
        v_mismatch = abs(v_out_model_end - v_out_obs_end) / max(abs(v_out_obs_end), 1e-9)
        if v_mismatch > STAGE7_V_OUT_TOLERANCE:
            stage7_skipped_reason = "hydraulic_V_out_mismatch"
            if verbose:
                print(f"  [stage7] skipped: |ΔV_out|/V_out = {v_mismatch*100:.1f}% "
                      f"> {STAGE7_V_OUT_TOLERANCE*100:.0f}%")
        else:
            ext_off_scalar = _scalar_metrics(ext_off)
            x0_ext, bounds_ext = [], []
            for name, transform, lo, hi in stage7_specs:
                cur = float(getattr(params_fit, name))
                if transform == "log10":
                    x0_ext.append(np.log10(np.clip(cur, lo, hi)))
                    bounds_ext.append((np.log10(lo), np.log10(hi)))
                else:
                    x0_ext.append(np.clip(cur, lo, hi))
                    bounds_ext.append((lo, hi))

            def _ext_params(x: np.ndarray) -> V60Params:
                kw = {}
                for j, (name, transform, lo, hi) in enumerate(stage7_specs):
                    v = 10.0 ** x[j] if transform == "log10" else float(x[j])
                    kw[name] = float(np.clip(v, lo, hi))
                return dataclasses.replace(params_fit, **kw)

            def _ext_resid(x: np.ndarray) -> np.ndarray:
                return np.asarray(_evaluate(_ext_params(x), tau_lag_fit, coarse=True)["residuals"], dtype=float)

            # log10 參數用絕對 dex 步長；線性參數改用相對步長（同一個 1e-3）
            ext_step = [HYD_LSQ_DIFF_STEP_DEX if tr == "log10" else HYD_LSQ_DIFF_STEP_DEX * max(abs(x), 1e-12)
                        for (_, tr, _, _), x in zip(stage7_specs, x0_ext)]
            res_ext = _stage_lsq(
                _ext_resid, x0_ext, [b[0] for b in bounds_ext], [b[1] for b in bounds_ext], step=ext_step)
            params_ext = _ext_params(np.atleast_1d(np.asarray(res_ext.x, dtype=float)))
            ext_new = _evaluate(params_ext, tau_lag_fit, coarse=True)
            if _accept(ext_new, ext_off_scalar):
                params_fit = params_ext
                res_stage7 = res_ext
            else:
                stage7_skipped_reason = "no_chi2_improvement"
            if verbose:
                print(f"  [stage7] Δχ²={ext_new['chi2'] - ext_off_scalar['chi2']:+.2f} "
                      f"→ {'accept' if res_stage7 is not None else 'reject'}")
        _stage_end("stage7_extraction", t0, nfev=_lsq_nsim(res_stage7) if res_stage7 else None)

    # ── Final：fine solver 重算 ─────────────────────────────────────────────
    t0 = _stage_start()
    # live 參數（F6b / F6d）：stage 1/2 的 (k, sat_rel_perm_exp, tau_wet_s) +
    # 被接受的 stage 4 / 5 / 7。`k_beta`、`tau_lag`、`U_liquid_dripper` 已凍結，
    # 不消耗自由度。thermal-only 模式的 stage 4 / 7 是否 live 沿用 summary。
    # 名單與計數由同一份 list 導出，dof 與 `fit_live_param_names` 不可能不一致。
    pref_live = res_stage4 is not None or bool(carry and carry["pref_live"])
    ext_live = res_stage7 is not None or bool(carry and carry["ext_live"])
    live_names = (
        ["k", "sat_rel_perm_exp"]
        + (["tau_wet_s"] if fit_tau_wet else [])
        + (["pref_flow_coeff"] if pref_live else [])
        + (list(thermal_names) if res_stage5 is not None else [])
        + ([n for n, *_ in EXTRACTION_FIT_PARAMS] if ext_live else [])
    )
    n_live = len(live_names)
    final = _chi2_evaluate(
        case, params_fit, tau_lag_fit,
        vessel_equivalent_ml=vessel_equivalent_ml,
        solver=SOLVER_FINE,
        k_beta_prior_psd=k_beta_prior_frozen,
        n_fit_params=n_live,
        keep_sim=True,
    )
    _stage_end("final_eval", t0, nfev=1)

    # ── Conditional CI（Δχ² = 3.84 × max(reduced χ², 1)）────────────────────
    ci: dict[str, dict] = {}
    if compute_ci:
        t0 = _stage_start()
        # 只對 live 參數做 CI。凍結參數（`k_beta`、`tau_lag`）的 conditional
        # slice 在數值上仍算得出來，但它不是信賴區間——那條曲線描述的是
        # 「若當初讓它自由會怎樣」，把它寫進 summary 的 `*_ci_*` 欄會讓讀者
        # 誤以為那是本次擬合的不確定度。要回答那個問題請看 identifiability。
        ci_specs = [
            ("k", float(params_fit.k)),
            ("sat_rel_perm_exp", float(params_fit.sat_rel_perm_exp)),
        ]
        if fit_tau_wet:
            ci_specs.append(("tau_wet_s", float(params_fit.tau_wet_s)))
        # 熱端（F11）：stage 5 被接受的 live 熱參數一併做 CI；凍結者不做（理由同上）。
        # 單點杯溫 case 維持 F6d 行為（λ_server 不做 CI），確保 4:11 的 summary 不變。
        if res_stage5 is not None and case["server_series_t"].size > 0:
            ci_specs.extend((n, float(getattr(params_fit, n))) for n in thermal_names)
        for name, center in ci_specs:
            ci[name] = profile_ci(
                params_fit, csv_path, name, default_ci_grid(center, n=7),
                tau_lag_s=tau_lag_fit,
                vessel_equivalent_ml=vessel_equivalent_ml,
                reduced_chi2=final["reduced_chi2"],
                k_beta_prior_psd=k_beta_prior_frozen,
                n_fit_params=n_live,
                case=case,
            )
        _stage_end("profile_ci", t0, nfev=7 * len(ci_specs))

    fit_wall = time.perf_counter() - fit_t0_wall
    fit_proc = time.process_time() - fit_t0_proc
    sim_final = final["sim"]
    obs_final = final["obs_layer"]
    pref_flow_active = bool(
        (fit_preferential_flow or carry is not None)
        and getattr(params_fit, "pref_flow_coeff", 0.0) > 0.0
    )

    info = {
        "csv_path": str(csv_path),
        "roast": roast_key,
        "protocol": protocol,
        "bloom_end_s": float(protocol.bloom_end_time()),
        "stage_res": {
            "stage1": res_stage1,
            "stage2": res_stage2,
            "stage4_pref": res_stage4,
            "stage5_server": res_stage5,
            # F6d：U 凍結後不再有 stage 6；key 保留（恆 None）以免讀取端 KeyError。
            "stage6_liq_dripper": None,
            "stage7_extraction": res_stage7,
        },
        "hydraulic_converged": hyd_converged,   # thermal-only 模式為 None（未執行 stage 1/2）
        "refit_scope": "full" if carry is None else "thermal_only",
        "carried_from_summary": "" if carry is None else carry["summary_path"],
        "sim_final": sim_final,
        "obs_layer": obs_final,
        # ── χ² 與結構檢定 ────────────────────────────────────────────────
        "chi2": final["chi2"],
        "chi2_hydraulic": final["chi2_hydraulic"],
        "chi2_data": final["chi2_data"],
        "reduced_chi2": final["reduced_chi2"],
        "dof": final["dof"],
        "n_obs": final["n_obs"],
        "chi2_terms": final["chi2_terms"],
        "chi2_prior_terms": final["chi2_prior_terms"],
        "total_loss": final["chi2"],
        "residual_lag1": final["residual_lag1"],
        "durbin_watson": final["durbin_watson"],
        "runs_z": final["runs_z"],
        **{k: final[k] for k in WHITENESS_REPORT_KEYS},
        "stop_operator": case.get("stop_operator", "q_threshold"),
        "stop_flow_time_csv_s": case.get("stop_flow_time_csv_s"),
        # ── 診斷指標 ────────────────────────────────────────────────────
        "rmse_ml": final["volume_rmse"],
        "velocity_rmse_mlps": final["velocity_rmse"],
        "retention_rmse_ml": final["retention_rmse_ml"],
        "retention_final_model_ml": final["retention_final_model_ml"],
        "retention_final_time_s": final.get("retention_final_time_s"),
        "retention_final_obs_ml": final["retention_final_obs_ml"],
        "paper_holdup_final_ml": final["paper_holdup_final_ml"],
        "water_balance_residual_ml": final["water_balance_residual_ml"],
        "energy_residual_fraction": final["energy_residual_fraction"],
        "clip_active_fraction": final["clip_active_fraction"],
        "clip_flag": final["clip_flag"],
        # ── 參數 ────────────────────────────────────────────────────────
        "k_fit": float(params_fit.k),
        "k_beta_fit": float(params_fit.k_beta),
        "k_beta_prior_psd": k_beta_prior_frozen,
        "k_beta_prior_sigma_dex": float(getattr(params_base, "k_beta_prior_sigma_dex", KBETA_PRIOR_SIGMA_DEX)),
        "k_beta_throat_fit": float(getattr(params_fit, "k_beta_throat_coeff", np.nan)),
        "k_beta_deposition_fit": float(getattr(params_fit, "k_beta_deposition_coeff", np.nan)),
        "k_beta_throat_prior": float(getattr(params_base, "k_beta_throat_prior", np.nan)),
        "k_beta_deposition_prior": float(getattr(params_base, "k_beta_deposition_prior", np.nan)),
        "tau_lag_s": float(tau_lag_fit),
        # ── F6b 自由度重配的顯式標記（summary / 報告 / reload 都依賴它）──────
        "k_beta_fixed_from_prior": True,
        "tau_lag_fixed": True,
        "tau_lag_fixed_s": float(TAU_LAG_FIXED_S),
        "sat_rel_perm_exp_prior": float(SAT_REL_PERM_EXP_PRIOR),
        "sat_rel_perm_exp_prior_sigma_dex": float(SAT_REL_PERM_EXP_PRIOR_SIGMA_DEX),
        "fit_live_param_names": ";".join(live_names),
        "tau_wet_s_fit": float(getattr(params_fit, "tau_wet_s", np.nan)),
        "fit_tau_wet": bool(fit_tau_wet),
        "tau_wet_bounds_s": f"{TAU_WET_BOUNDS_S[0]:g};{TAU_WET_BOUNDS_S[1]:g}",
        "tau_wet_at_bound": bool(
            fit_tau_wet and (
                float(getattr(params_fit, "tau_wet_s", 0.0)) >= TAU_WET_BOUNDS_S[1] * 0.99
                or float(getattr(params_fit, "tau_wet_s", 0.0)) <= TAU_WET_BOUNDS_S[0] * 1.01
            )
        ),
        # 欄名保留 `_fit`（讀取端相容）；值自 F6d 起恆為凍結值，由 `_fixed` 標明。
        "U_liquid_dripper_fit": float(getattr(params_fit, "U_liquid_dripper_W_m2K", np.nan) or np.nan),
        "U_liquid_dripper_prior": float(U_LIQUID_DRIPPER_PRIOR_W_M2K),
        "U_liquid_dripper_fixed": "U_liquid_dripper_W_m2K" not in live_names,
        "thermal_fit_param_names": ";".join(thermal_names),
        "fit_preferential_flow": pref_flow_active,
        "pref_flow_coeff_fit": float(getattr(params_fit, "pref_flow_coeff", 0.0)),
        "pref_flow_open_rate_fit": float(getattr(params_fit, "pref_flow_open_rate", 0.0)),
        "pref_flow_tau_decay_fit": float(getattr(params_fit, "pref_flow_tau_decay", 0.0)),
        "pref_flow_open_rate_fixed": float(pref_open_rate_fixed),
        "pref_flow_tau_decay_fixed": float(pref_tau_decay_fixed),
        # ── 觀測序列 ────────────────────────────────────────────────────
        "t_obs_s": t_obs,
        "v_in_obs_ml": case["v_in_obs"],
        "v_out_obs_ml": v_out_obs,
        "retained_obs_ml": case["retained_obs"],
        "retention_basis": case["retention_basis"],
        # 量測紀錄品質旗標（F6b）：一路帶到 summary / benchmark CSV，供 F7b 揭露。
        "data_quality_flags": list(case.get("data_quality_flags", [])),
        # F9 量測預處理：逐列修正紀錄、注水率上限、逐點 V_out σ。
        "preprocess_corrections": case["preprocess_corrections"],
        "max_pour_rate_g_s": case["max_pour_rate_g_s"],
        "sigma_v_obs_ml": case["sigma_v_obs_ml"],
        # F10：量測來源 / 時間基準 / 抽樣（含實際使用的 reading_time_sigma_s）。
        **_case_provenance(case),
        # F10：完整觀測格點上的模型序列與同一次沖煮的熱時序診斷（不進 χ²）。
        **full_series_diagnostics(case, sim_final, obs_final),
        "model_v_out_ml": obs_final["v_cup_ml"],
        "fit_mask": fit_mask,
        "q_obs_mlps": case["q_obs_mlps"],
        "q_pred_obs_mlps": final["q_pred_obs_mlps"],
        "v_pred_obs_ml": final["v_pred_obs_ml"],
        # 模型保水（床內 + 出口暫存 + 濾紙潤濕）插到量測時刻，供 viz 直接畫。
        "retention_pred_obs_ml": final["retention_pred_obs_ml"],
        "model_q_out_mlps": obs_final["q_cup_mlps"],
        "model_T_out_C": obs_final["T_cup_C"],
        # ── 觀測層對應 ──────────────────────────────────────────────────
        "stop_flow_time_s": stop_flow_time_s,
        "cup_stop_time_s": final["cup_stop_time_s"],
        "cup_stop_time_error_s": final["cup_stop_time_error_s"],
        "drain_time_error_s": final["cup_stop_time_error_s"],   # deprecated 別名
        "final_cup_temp_C": final_cup_temp_C,
        "final_temp_read_time_s": case["final_temp_read_time_s"],
        "mixed_cup_temp_C": final["mixed_cup_temp_C"],
        "cup_temp_error_C": final["cup_temp_error_C"],
        # F11：χ² 分項與熱時序（進 χ² 的點）摘要。
        **thermal_series_summary(final),
        "vessel_equivalent_ml": vessel_equivalent_ml,
        # F11：影片 case 的 stage 5 擬的是 U；λ_server 是否為自由度以 live 名單為準。
        "fit_server_cooling": "lambda_server_ambient" in live_names,
        "lambda_server_fixed": "lambda_server_ambient" not in live_names,
        "server_cooling_lambda_fit": float(getattr(params_fit, "lambda_server_ambient", 0.0)),
        "fit_liquid_dripper_lambda": False,   # F6d：液體→濾杯熱導已凍結
        "lambda_liquid_dripper_fit": float(getattr(params_fit, "lambda_liquid_dripper", 0.0)),
        "lambda_liquid_dripper_prior": float(MEASURED_LIQUID_DRIPPER_LAMBDA),
        # ── 萃取 ────────────────────────────────────────────────────────
        "final_tds_gl_obs": final_tds_gl_obs,
        "final_tds_gl_pred": final["tds_pred_measured_denominator"],
        "tds_pred_measured_denominator": final["tds_pred_measured_denominator"],
        "tds_error_gl": final["tds_error_gl"],
        "m_extracted_pred_g": final["m_extracted_pred_g"],
        "fit_extraction": bool(ext_live),
        "stage7_skipped_reason": stage7_skipped_reason,
        "extraction_fit_params": {
            name: float(getattr(params_fit, name))
            for name, *_ in EXTRACTION_FIT_PARAMS
            if hasattr(params_fit, name)
        },
        "k_ext_slow_coef_fit": float(getattr(params_fit, "k_ext_slow_coef", 0.0)),
        "k_ext_fast_coef_fit": float(getattr(params_fit, "k_ext_fast_coef", 0.0)),
        "max_EY_fit": float(getattr(params_fit, "max_EY", 0.0)),
        # ── 其他 ────────────────────────────────────────────────────────
        "h_bed_cm": float(params_fit.h_bed * 100.0),
        "rho_bulk_dry_g_ml": float(params_fit.rho_bulk_dry_g_ml),
        "axial_node_count": int(getattr(params_fit, "axial_node_count", 1)),
        "sat_rel_perm_residual_fit": float(getattr(params_fit, "sat_rel_perm_residual", np.nan)),
        "sat_rel_perm_exp_fit": float(getattr(params_fit, "sat_rel_perm_exp", np.nan)),
        "ci": ci,
        "stage_timings": stage_timings,
        "fit_wall_s": float(fit_wall),
        "fit_process_s": float(fit_proc),
        "loss_cache_entries": len(loss_cache),
    }

    if verbose:
        print_flow_fit_report(info)
    return params_fit, info


def print_flow_fit_report(info: dict) -> None:
    """
    以可掃描格式列印一次擬合的結果（AGENTS.md §8 的輸出格式要求）。
    """
    ci = info.get("ci", {})

    def _ci_str(name: str) -> str:
        row = ci.get(name)
        if row is None:
            return ""
        lo = "-inf" if row["ci_lo"] is None else f"{row['ci_lo']:.4g}"
        hi = "+inf" if row["ci_hi"] is None else f"{row['ci_hi']:.4g}"
        return f"  CI95 [{lo}, {hi}]"

    print("=== Measured Flow Fit (sigma-normalised chi2) ===")
    print(f"  CSV            : {info['csv_path']}")
    print(f"  profile        : {info.get('profile_source', 'log')} ({info.get('profile_path', '')}); "
          f"time_base {info.get('time_base', '')}, timer rate {info.get('scale_timer_rate_applied')}, "
          f"sigma_t {info.get('reading_time_sigma_s')} s, stride {info.get('fit_stride_s')}")
    print(f"  chi2           : {info['chi2']:.2f}   (data {info['chi2_data']:.2f}"
          f" + prior {info['chi2'] - info['chi2_data']:.2f})")
    print(f"  reduced chi2   : {info['reduced_chi2']:.2f}   (dof {info['dof']}, N_obs {info['n_obs']})")
    terms = info["chi2_terms"]
    total_terms = max(sum(terms.values()), 1e-12)
    print("  --- chi2 breakdown ---")
    for key, val in sorted(terms.items(), key=lambda kv: -kv[1]):
        print(f"    {key:<16}: {val:10.2f}  ({val/total_terms*100:5.1f}%)")
    for key, val in info["chi2_prior_terms"].items():
        print(f"    prior:{key:<10}: {val:10.2f}")
    print("  --- residual structure (V_out) ---")
    print(f"    lag-1 autocorr : {info['residual_lag1']:+.3f}   (white noise ~ 0)")
    print(f"    Durbin-Watson  : {info['durbin_watson']:.3f}   (white noise ~ 2)")
    print(f"    runs-test z    : {info['runs_z']:+.2f}   (|z| < 2 = random)")
    print("  --- parameters ---")
    print(f"    live params    : {info.get('fit_live_param_names', '')}")
    if info.get("refit_scope") == "thermal_only":
        print(f"    refit scope    : thermal_only (hydraulic / extraction carried from "
              f"{info.get('carried_from_summary', '')})")
    print(f"    k              : {info['k_fit']:.4e} m^2{_ci_str('k')}")
    print(f"    sat_rel_perm_n : {info['sat_rel_perm_exp_fit']:.3f}{_ci_str('sat_rel_perm_exp')}"
          f"   (prior {info.get('sat_rel_perm_exp_prior', float('nan')):.1f}, "
          f"sigma {info.get('sat_rel_perm_exp_prior_sigma_dex', float('nan')):.2f} dex)")
    kb_tag = " [FIXED = PSD prior]" if info.get("k_beta_fixed_from_prior") else ""
    print(f"    k_beta         : {info['k_beta_fit']:.4e} 1/m^3{kb_tag}")
    print(f"      prior (PSD)  : {info['k_beta_prior_psd']:.4e} "
          f"(sigma {info['k_beta_prior_sigma_dex']:.2f} dex, frozen at fit start)")
    tl_tag = " [FIXED, Class B geometry]" if info.get("tau_lag_fixed") else ""
    print(f"    tau_lag        : {info['tau_lag_s']:.3f} s{tl_tag}")
    if info.get("fit_tau_wet"):
        bnd = "  [AT BOUND]" if info.get("tau_wet_at_bound") else ""
        print(f"    tau_wet        : {info['tau_wet_s_fit']:.2f} s{_ci_str('tau_wet_s')}"
              f"   bounds {info.get('tau_wet_bounds_s','')}{bnd}")
    u_tag = " [FIXED = prior]" if info.get("U_liquid_dripper_fixed") else ""
    print(f"    U_liq_dripper  : {info['U_liquid_dripper_fit']:.1f} W/m2K{u_tag}"
          f"{_ci_str('U_liquid_dripper_W_m2K')}")
    ls_tag = " [FIXED, physical estimate]" if info.get("lambda_server_fixed") else ""
    print(f"    lambda_server  : {info['server_cooling_lambda_fit']:.3e} 1/s{ls_tag}"
          f"{_ci_str('lambda_server_ambient')}")
    print("  --- diagnostics (not in loss) ---")
    print(f"    V_out RMSE     : {info['rmse_ml']:.2f} mL")
    print(f"    q_out RMSE     : {info['velocity_rmse_mlps']:.3f} mL/s")
    print(f"    retention RMSE : {info['retention_rmse_ml']:.2f} mL "
          f"(final model {info['retention_final_model_ml']:.1f} vs obs {info['retention_final_obs_ml']:.1f}"
          f", incl. paper {info.get('paper_holdup_final_ml', 0.0):.1f})")
    print(f"    cup stop error : {info['cup_stop_time_error_s']:+.2f} s")
    if info.get("cup_temp_error_C") is not None:
        print(f"    cup temp error : {info['cup_temp_error_C']:+.2f} degC "
              f"(read at t = {info['final_temp_read_time_s']:.0f} s)")
    if info.get("tds_error_gl") is not None:
        print(f"    TDS error      : {info['tds_error_gl']:+.2f} g/L "
              f"(measured V_out denominator)")
    if info.get("thermal_video_server_n"):
        print(f"    [video thermal, not in loss] server RMSE {info['thermal_video_server_rmse_C']:.2f} degC "
              f"(bias {info['thermal_video_server_bias_C']:+.2f}, n {info['thermal_video_server_n']}); "
              f"outflow RMSE {info['thermal_video_outflow_rmse_C']:.2f} degC "
              f"(bias {info['thermal_video_outflow_bias_C']:+.2f}, n {info['thermal_video_outflow_n']})")
    print(f"    water residual : {info['water_balance_residual_ml']:.2e} mL"
          f"   clip {info['clip_active_fraction']*100:.2f}%")
    if info.get("stage7_skipped_reason"):
        print(f"    stage7 skipped : {info['stage7_skipped_reason']}")


def save_flow_fit_summary_csv(output_path: str | Path, info: dict) -> None:
    """
    將流動標定摘要寫入 CSV。

    What: 輸出擬合參數、χ² 與結構檢定、CI 區間與模擬關鍵終值。
    Why:  流動標定通常會反覆迭代，摘要 CSV 比 console log 更適合版本管理；
          benchmark / identifiability / showcase 三條路徑都由這份 CSV reload
          calibrated state，因此**凍結的 prior anchor 必須寫進來**，否則
          reload 時會用 fit 後的 `k_beta` 反推出不同的 prior 中心（AUD-6）。

    欄位相容性（expand 期）：
      - `drain_time_error_s` 保留一個週期，值等同新名 `cup_stop_time_error_s`。
        它從來就不是「床層排乾時間」的誤差，而是**杯中目視停流**的誤差。
      - `drain_time_s` 為模型端診斷量（床層出口 q < 0.05 mL/s 的時刻），
        與量測的 `stop_flow_time_s` 不是同一個觀測面，不可直接相減。
    """
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ci = info.get("ci", {}) or {}

    def _ci(name: str, side: str):
        row = ci.get(name)
        return None if row is None else row.get(f"ci_{side}")

    row = {
        "csv_path": info["csv_path"],
        "roast": info["roast"],
        # ── 擬合參數 ────────────────────────────────────────────────────
        "k_fit": info["k_fit"],
        "k_beta_fit": info["k_beta_fit"],
        "k_beta_prior_psd": info.get("k_beta_prior_psd"),
        "k_beta_prior_sigma_dex": info.get("k_beta_prior_sigma_dex"),
        "k_beta_throat_fit": info.get("k_beta_throat_fit"),
        "k_beta_deposition_fit": info.get("k_beta_deposition_fit"),
        "k_beta_throat_prior": info.get("k_beta_throat_prior"),
        "k_beta_deposition_prior": info.get("k_beta_deposition_prior"),
        "tau_lag_s": info.get("tau_lag_s"),
        # ── F6b 自由度重配標記 ──────────────────────────────────────────
        # 讀 summary 的人必須能分辨「這個數字是擬出來的」還是「凍結的」。
        "k_beta_fixed_from_prior": info.get("k_beta_fixed_from_prior"),
        "tau_lag_fixed": info.get("tau_lag_fixed"),
        "tau_lag_fixed_s": info.get("tau_lag_fixed_s"),
        "fit_live_param_names": info.get("fit_live_param_names"),
        # 量測紀錄品質旗標（F6b）。非空 → 該 case 的校準值受紀錄限制，
        # 不得當成獨立的交叉驗證結果（見 measured_io.flow_profile_quality_flags）。
        "data_quality_flags": ";".join(info.get("data_quality_flags", []) or []),
        # F9 量測預處理（`preprocess.preprocess_flow_profile`）：修正紀錄（分號分隔，
        # 空 = 無修正）、推得的注水率上限、讀取時刻 σ。
        "preprocess_corrections": info.get("preprocess_corrections", ""),
        "max_pour_rate_g_s": info.get("max_pour_rate_g_s"),
        "reading_time_sigma_s": info.get("reading_time_sigma_s"),
        # F10：量測來源（video = 錄影逐格；log = 手寫紀錄表）、實際讀的檔、時間基準、
        # 秤計時器速率換算（log = SCALE_TIMER_RATE；video = 1.0）、χ² 抽樣間隔、杯溫來源。
        "profile_source": info.get("profile_source", "log"),
        "profile_path": info.get("profile_path", ""),
        "video_id": info.get("video_id", ""),
        "time_base": info.get("time_base", ""),
        "scale_timer_rate_applied": info.get("scale_timer_rate_applied"),
        "fit_stride_s": info.get("fit_stride_s"),
        "final_coffee_temp_source": info.get("final_coffee_temp_source", ""),
        "sat_rel_perm_exp_prior": info.get("sat_rel_perm_exp_prior"),
        "sat_rel_perm_exp_prior_sigma_dex": info.get("sat_rel_perm_exp_prior_sigma_dex"),
        "tau_wet_s_fit": info.get("tau_wet_s_fit"),
        "tau_wet_bounds_s": info.get("tau_wet_bounds_s"),
        "tau_wet_at_bound": info.get("tau_wet_at_bound"),
        "U_liquid_dripper_fit": info.get("U_liquid_dripper_fit"),
        "U_liquid_dripper_prior": info.get("U_liquid_dripper_prior"),
        # F6d：True = U 凍結在 prior 中心、不是本次擬合的自由度（`_fit` 欄只是回報值）。
        "U_liquid_dripper_fixed": info.get("U_liquid_dripper_fixed"),
        # full = 全部 stage 都在這次執行；thermal_only = 只跑 stage 5，水力 / 萃取
        # 參數沿用 `carried_from_summary`；multi-start 不重跑，CI 是在沿用點上重算的
        # conditional slice。
        "refit_scope": info.get("refit_scope", "full"),
        "carried_from_summary": info.get("carried_from_summary", ""),
        # ── CI（conditional slice，Δχ² = 3.84 × max(reduced χ², 1)）──────
        "k_ci_lo": _ci("k", "lo"),
        "k_ci_hi": _ci("k", "hi"),
        # `k_beta` / `tau_lag` 自 F6b 起為凍結參數，CI 欄恆為空（欄位保留以免
        # 破壞既有讀取端；空值即「此參數不是本次擬合的自由度」）。
        "k_beta_ci_lo": _ci("k_beta", "lo"),
        "k_beta_ci_hi": _ci("k_beta", "hi"),
        "tau_lag_ci_lo": _ci("tau_lag_s", "lo"),
        "tau_lag_ci_hi": _ci("tau_lag_s", "hi"),
        "sat_rel_perm_exp_ci_lo": _ci("sat_rel_perm_exp", "lo"),
        "sat_rel_perm_exp_ci_hi": _ci("sat_rel_perm_exp", "hi"),
        "tau_wet_ci_lo": _ci("tau_wet_s", "lo"),
        "tau_wet_ci_hi": _ci("tau_wet_s", "hi"),
        # U：單點杯溫 case 凍結（F6d）→ 空；影片時序 case 若 U 為 live（F11）才有值。
        "U_liquid_dripper_ci_lo": _ci("U_liquid_dripper_W_m2K", "lo"),
        "U_liquid_dripper_ci_hi": _ci("U_liquid_dripper_W_m2K", "hi"),
        # ── χ² 與殘差結構 ───────────────────────────────────────────────
        "chi2": info.get("chi2"),
        "chi2_hydraulic": info.get("chi2_hydraulic"),
        "chi2_data": info.get("chi2_data"),
        "reduced_chi2": info.get("reduced_chi2"),
        "dof": info.get("dof"),
        "n_obs": info.get("n_obs"),
        "residual_lag1": info.get("residual_lag1"),
        "durbin_watson": info.get("durbin_watson"),
        "runs_z": info.get("runs_z"),
        # F12a：白噪音檢定的基準（標準化殘差）與附報欄（σ-class ≤ 6 mL 子序列、舊 mL 殘差）
        **{k: info.get(k) for k in WHITENESS_REPORT_KEYS},
        # ── 診斷指標（不進 loss）────────────────────────────────────────
        "rmse_ml": info["rmse_ml"],
        "velocity_rmse_mlps": info.get("velocity_rmse_mlps"),
        "retention_rmse_ml": info.get("retention_rmse_ml"),
        "retention_final_model_ml": info.get("retention_final_model_ml"),
        "retention_final_obs_ml": info.get("retention_final_obs_ml"),
        "retention_final_time_s": info.get("retention_final_time_s"),
        "paper_holdup_final_ml": info.get("paper_holdup_final_ml"),
        "water_balance_residual_ml": info.get("water_balance_residual_ml"),
        "energy_residual_fraction": info.get("energy_residual_fraction"),
        "clip_active_fraction": info.get("clip_active_fraction"),
        # ── 時間標記 ────────────────────────────────────────────────────
        "brew_time_s": float(info["sim_final"]["brew_time"]),
        "drain_time_s": float(info["sim_final"]["drain_time"]),   # 模型端診斷量，非觀測量
        "stop_flow_time_s": info.get("stop_flow_time_s"),
        # F12a：停流觀測算子（level = 影片液位運算子；q_threshold = 紀錄表目視最後一滴）
        "stop_operator": info.get("stop_operator"),
        "stop_flow_time_csv_s": info.get("stop_flow_time_csv_s"),
        "dripper_removed_time_s": info.get("dripper_removed_time_s"),
        "thermo_break_s": info.get("thermo_break_s"),
        "model_q_at_thermo_break_mlps": info.get("model_q_at_thermo_break_mlps"),
        "cup_stop_time_s": info.get("cup_stop_time_s"),
        "cup_stop_time_error_s": info.get("cup_stop_time_error_s"),
        "drain_time_error_s": info.get("cup_stop_time_error_s"),  # deprecated 別名
        "final_temp_read_time_s": info.get("final_temp_read_time_s"),
        "v_out_final_ml": float(info.get("model_v_out_ml", info["sim_final"]["v_out_ml"])[-1]),
        # ── 幾何 / 硬體 ─────────────────────────────────────────────────
        "h_bed_cm": info.get("h_bed_cm"),
        "rho_bulk_dry_g_ml": info.get("rho_bulk_dry_g_ml"),
        "axial_node_count": info.get("axial_node_count", info["sim_final"].get("axial_node_count")),
        # F2b 之後 `sat_rel_perm_residual` 的預設為 0（殘餘飽和已由 V_imm 顯式攜帶）；
        # 舊 summary 的 0.18 不可 reload（見 benchmark._load_measured_benchmark_state）。
        "sat_rel_perm_residual_fit": info.get("sat_rel_perm_residual_fit"),
        "sat_rel_perm_exp_fit": info.get("sat_rel_perm_exp_fit"),
        # ── 熱端 ────────────────────────────────────────────────────────
        "final_cup_temp_C": info.get("final_cup_temp_C"),
        "mixed_cup_temp_C": info.get("mixed_cup_temp_C"),
        "cup_temp_error_C": info.get("cup_temp_error_C"),
        # F10 熱時序診斷（影片版；不進 χ²）：模型 − 量測的 RMSE / 平均偏差 / 點數。
        "thermal_video_server_rmse_C": info.get("thermal_video_server_rmse_C"),
        "thermal_video_server_bias_C": info.get("thermal_video_server_bias_C"),
        "thermal_video_server_n": info.get("thermal_video_server_n"),
        "thermal_video_outflow_rmse_C": info.get("thermal_video_outflow_rmse_C"),
        "thermal_video_outflow_bias_C": info.get("thermal_video_outflow_bias_C"),
        "thermal_video_outflow_n": info.get("thermal_video_outflow_n"),
        "thermal_video_outflow_gated_rmse_C": info.get("thermal_video_outflow_gated_rmse_C"),
        "thermal_video_outflow_gated_bias_C": info.get("thermal_video_outflow_gated_bias_C"),
        "thermal_video_outflow_gated_n": info.get("thermal_video_outflow_gated_n"),
        # F11：熱時序進 χ²。chi2 分項、點數、V_immersion 與觀測窗設定、模型 − 量測偏差。
        "chi2_term_volume": info.get("chi2_term_volume"),
        "chi2_term_stop_time": info.get("chi2_term_stop_time"),
        "chi2_term_cup_temp": info.get("chi2_term_cup_temp"),
        "chi2_term_extracted_mass": info.get("chi2_term_extracted_mass"),
        "chi2_term_server_temp_series": info.get("chi2_term_server_temp_series"),
        "chi2_term_outflow_temp_series": info.get("chi2_term_outflow_temp_series"),
        "server_series_n": info.get("server_series_n"),
        "server_series_rmse_C": info.get("server_series_rmse_C"),
        "server_series_bias_C": info.get("server_series_bias_C"),
        "outflow_series_n": info.get("outflow_series_n"),
        "outflow_series_rmse_C": info.get("outflow_series_rmse_C"),
        "outflow_series_bias_C": info.get("outflow_series_bias_C"),
        "v_immersion_ml": info.get("v_immersion_ml"),
        "server_series_min_v_ml": info.get("server_series_min_v_ml"),
        "server_series_qc": info.get("server_series_qc"),
        "server_energy_closure_c_eff_ml": info.get("server_energy_closure_c_eff_ml"),
        "outflow_temp_series_in_chi2": info.get("outflow_temp_series_in_chi2"),
        "server_series_excluded": info.get("server_series_excluded"),
        "outflow_series_excluded": info.get("outflow_series_excluded"),
        "thermal_fit_param_names": info.get("thermal_fit_param_names"),
        "vessel_equivalent_ml": info.get("vessel_equivalent_ml"),
        "fit_server_cooling": info.get("fit_server_cooling"),
        "server_cooling_lambda_fit": info.get("server_cooling_lambda_fit"),
        "lambda_server_fixed": info.get("lambda_server_fixed"),
        "server_cooling_lambda_ci_lo": _ci("lambda_server_ambient", "lo"),
        "server_cooling_lambda_ci_hi": _ci("lambda_server_ambient", "hi"),
        "fit_liquid_dripper_lambda": info.get("fit_liquid_dripper_lambda"),
        "lambda_liquid_dripper_fit": info.get("lambda_liquid_dripper_fit"),
        "lambda_liquid_dripper_prior": info.get("lambda_liquid_dripper_prior"),
        # ── preferential flow ───────────────────────────────────────────
        "fit_preferential_flow": info.get("fit_preferential_flow"),
        "pref_flow_coeff_fit": info.get("pref_flow_coeff_fit"),
        "pref_flow_open_rate_fit": info.get("pref_flow_open_rate_fit"),
        "pref_flow_tau_decay_fit": info.get("pref_flow_tau_decay_fit"),
        "pref_flow_open_rate_fixed": info.get("pref_flow_open_rate_fixed"),
        "pref_flow_tau_decay_fixed": info.get("pref_flow_tau_decay_fixed"),
        # ── 萃取（stage 7，由 EXTRACTION_FIT_PARAMS 驅動）───────────────
        "fit_extraction": info.get("fit_extraction"),
        "stage7_skipped_reason": info.get("stage7_skipped_reason", ""),
        "extraction_fit_param_names": ";".join(n for n, *_ in EXTRACTION_FIT_PARAMS),
        # repr = 完整 float 精度（round-trip 精確）。Why：舊版 `.10e` 截斷使 reload 的
        # tau_tort 與 fit 相差 ~2e-12（相對），在 rtol 1e-7 的 χ² 路徑噪音下即造成
        # canonical fit/reload χ² 9.970 vs 10.040（EXP-20260928-F12c 追查）。
        "extraction_fit_param_values": ";".join(
            repr(float(v)) for v in (info.get("extraction_fit_params", {}) or {}).values()
        ),
        "k_ext_slow_coef_fit": info.get("k_ext_slow_coef_fit"),
        "k_ext_fast_coef_fit": info.get("k_ext_fast_coef_fit"),
        "max_EY_fit": info.get("max_EY_fit"),
        "final_tds_gl_obs": info.get("final_tds_gl_obs"),
        "final_tds_gl_pred": info.get("final_tds_gl_pred"),
        "tds_pred_measured_denominator": info.get("tds_pred_measured_denominator"),
        "tds_error_gl": info.get("tds_error_gl"),
        "m_extracted_pred_g": info.get("m_extracted_pred_g"),
    }
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)




def _sibling_summary_row(csv_path: str | Path) -> dict | None:
    """
    讀取與 `csv_path` **同目錄**的 calibrated summary（warm-start 用）。

    Why: 舊版硬編碼 `DEFAULT_MEASURED_FLOW_FIT_SUMMARY`（kinu29 4:11 的 canonical
         summary）作為所有 case 的 warm-start，於是 kinu27 / kinu28 的 multi-start
         有一個起點是別的 case 的解——實測 kinu27 與 kinu28 的 `k_fit` 位元相同，
         代表這兩個 case 根本沒有各自收斂，只是被同一個起點吸住（AUD）。
         改為只讀同目錄的 summary；找不到就不用這個起點。
    """
    case_dir = Path(csv_path).resolve().parent
    # 只認 flow-fit summary：同目錄還有 `*_psd_summary.csv` 與
    # `benchmark_suite_summary.csv`，後者也有 `k_fit` 欄，會被誤當 warm-start。
    # 短 stem `*_flow_fit_summary.csv` 優先，legacy `*_flow_fit_*_summary.csv` 作 fallback
    # （F6，2026-09-24：只留 legacy pattern 時短 stem 不會被 glob 命中，
    #   warm-start 起點會**靜默消失**——測試 `TestWarmStart` 抓到了這一點）。
    cands = sorted(case_dir.glob("*_flow_fit_summary.csv")) \
        + sorted(case_dir.glob("*_flow_fit_*_summary.csv"))
    for cand in cands:
        try:
            with cand.open(encoding="utf-8") as f:
                row = next(csv.DictReader(f), None)
        except (OSError, StopIteration):
            continue
        if row is not None and row.get("k_fit"):
            return row
    return None


# ── multi-start 設計（F6b）──────────────────────────────────────────────────
# What: stage 1/2 的三個 live 參數 (k, sat_rel_perm_exp, tau_wet_s) 上的 Latin
#       hypercube 起點數與亂數種子。
# Why:  固定 seed 的 LHS：起點在每個維度上分層均勻，且完全可重現（F6b）。
#       起點數 2（+ sibling warm-start = 3）：水力 stage 改為 least_squares 後，四案 7 起點
#       全部收斂到同一點（χ² span ≤ 0.006，EXP-20261005-HYD-LSQ）；F6 §4.4 與 F12c/F13 記錄的
#       分離 basin 經查是 Powell 未收斂。保留多起點作為非單峰的偵測器，不再靠數量覆蓋 basin。
MULTI_START_LHS_N = 2
MULTI_START_SEED = 20260924
# LHS 取樣區間（k 與 sat_rel_perm_exp 走 log10、tau_wet 走線性）。
# 刻意**窄於** optimizer bounds：起點不需要覆蓋到邊界，覆蓋到邊界只會浪費
# 一個起點在必然被推回來的位置上。
MULTI_START_K_RANGE_M2 = (2.0e-11, 1.0e-9)
MULTI_START_TAU_WET_RANGE_S = (10.0, 60.0)


def _latin_hypercube_starts(n: int, seed: int) -> list[V60Params]:
    """
    在 (log k, log sat_rel_perm_exp, tau_wet_s) 上取 n 個 Latin hypercube 起點。

    What: 每個維度切成 n 個等寬層，各層取一個亂數點後獨立打亂配對。
    Why:  純隨機取樣在 n 小時很容易在某個維度上擠成一團；LHS 保證每個維度
          的邊際分布一定是分層均勻的，這正是我們要的「起點真的分散」。
          seed 固定 → 同一份程式碼永遠得到同一組起點，結果可重跑。
    """
    rng = np.random.default_rng(seed)
    strata = (np.arange(n) + rng.random(n)) / n          # shape (n,)
    axes = []
    for _ in range(3):
        axes.append(rng.permutation(strata))
    lk = np.log10(MULTI_START_K_RANGE_M2[0]) + axes[0] * (
        np.log10(MULTI_START_K_RANGE_M2[1]) - np.log10(MULTI_START_K_RANGE_M2[0]))
    ln = np.log10(SAT_REL_PERM_EXP_BOUNDS[0]) + axes[1] * (
        np.log10(SAT_REL_PERM_EXP_BOUNDS[1]) - np.log10(SAT_REL_PERM_EXP_BOUNDS[0]))
    tw = MULTI_START_TAU_WET_RANGE_S[0] + axes[2] * (
        MULTI_START_TAU_WET_RANGE_S[1] - MULTI_START_TAU_WET_RANGE_S[0])
    return [
        V60Params(k=float(10.0 ** lk[i]),
                  sat_rel_perm_exp=float(10.0 ** ln[i]),
                  tau_wet_s=float(tw[i]))
        for i in range(n)
    ]


# 子行程內把 BLAS / OpenMP 執行緒數限為 1。
# Why: N 個 worker 各自開滿核心數的 BLAS 執行緒會超訂 CPU。這些變數在 BLAS 載入時
#      才被讀取，而 spawn 子行程在執行 initializer 前就已 import numpy，所以必須在
#      子行程誕生前寫進父行程環境（子行程繼承），pool 結束後還原。
_BLAS_THREAD_ENV_VARS = (
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
)


@contextlib.contextmanager
def _single_thread_blas_env():
    saved = {k: os.environ.get(k) for k in _BLAS_THREAD_ENV_VARS}
    os.environ.update({k: "1" for k in _BLAS_THREAD_ENV_VARS})
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _start_tau_wet_init(p_init: V60Params) -> float:
    return float(getattr(p_init, "tau_wet_s", TAU_WET_INIT_S) or TAU_WET_INIT_S)


def _fit_one_start(
    i: int,
    p_init: V60Params,
    csv_path: str | Path,
    fit_kwargs: dict,
    verbose: bool,
) -> dict:
    """
    What: multi-start 的單一起點擬合；串行與平行路徑共用。
    Why:  module-level 才能被 spawn 子行程 pickle；兩條路徑呼叫同一函式，
          保證每個起點的計算逐位元相同。
    """
    tau_wet_init = _start_tau_wet_init(p_init)
    p_fit, info = fit_k_kbeta_from_flow_profile(
        csv_path=csv_path,
        params_init=p_init,
        tau_wet_init_s=tau_wet_init,
        verbose=verbose,
        **fit_kwargs,
    )
    return {
        "start_idx": i,
        "k_init": float(p_init.k),
        "sat_rel_perm_exp_init": float(p_init.sat_rel_perm_exp),
        "tau_wet_init_s": tau_wet_init,
        "k_beta_init": float(p_init.k_beta),
        "k_fit": float(info["k_fit"]),
        "k_beta_fit": float(info["k_beta_fit"]),
        "sat_rel_perm_exp_fit": float(info["sat_rel_perm_exp_fit"]),
        "tau_wet_s_fit": float(info.get("tau_wet_s_fit", np.nan)),
        "tau_lag_fit": float(info["tau_lag_s"]),
        "rmse_ml": float(info["rmse_ml"]),
        "chi2": float(info["chi2"]),
        "reduced_chi2": float(info["reduced_chi2"]),
        "total_loss": float(info["chi2"]),
        "params_fit": p_fit,
        "info": info,
    }


def fit_with_multi_start(
    csv_path: str | Path,
    starts: list[V60Params] | None = None,
    fit_preferential_flow: bool = True,
    pref_open_rate_fixed: float = DEFAULT_PREF_FLOW_OPEN_RATE_FIXED,
    pref_tau_decay_fixed: float = DEFAULT_PREF_FLOW_TAU_DECAY_FIXED,
    compute_ci: bool = True,
    verbose: bool = True,
    max_workers: int | None = None,
) -> tuple[V60Params, dict]:
    """
    Multi-start wrapper：對 N 個起點各跑一次擬合，取最低 χ² 者為 canonical fit。

    平行化：起點彼此獨立，各起點在獨立 spawn 子行程中執行（worker 數預設
    `min(len(starts), os.cpu_count())`）。`max_workers=1` 在主行程串行執行、
    不開 pool。兩條路徑每個起點的計算完全相同，結果依起點 index 收集。

    What（F6b 起）：
        `MULTI_START_LHS_N` 個固定 seed 的 Latin hypercube 起點，覆蓋 stage 1/2
        的三個 live 參數 `(k, sat_rel_perm_exp, tau_wet_s)`；若同目錄有既有
        flow-fit summary，再追加一個 sibling warm-start。所有起點的 χ² 與參數
        都記進 `multi_start_results`。

    Why:
        F6 §4.4 顯示 3 個起點不足以定位 basin（兩組起點差 97.8 χ²，組內 spread
        只有 ~2%）。起點數提到 6 並改用分層取樣，是為了讓「χ² surface 有幾個
        basin」變成一個**可回答**的問題——如果 6 個 LHS 起點仍收到分離的 χ²，
        那就是模型的性質，要如實記錄，不是再加起點去掩蓋。
    """
    if starts is None:
        starts = _latin_hypercube_starts(MULTI_START_LHS_N, MULTI_START_SEED)
        last = _sibling_summary_row(csv_path)
        if last is not None:
            # sibling warm-start：只取 `k`，因為 `k_beta` 自 F6b 起凍結、
            # `tau_lag` 已退出 fit，舊 summary 的那兩欄不再是起點資訊。
            try:
                starts.append(V60Params(
                    k=float(last["k_fit"]),
                    sat_rel_perm_exp=float(
                        last.get("sat_rel_perm_exp_fit") or SAT_REL_PERM_EXP_INIT),
                    tau_wet_s=float(last.get("tau_wet_s_fit") or TAU_WET_INIT_S),
                ))
            except (TypeError, ValueError):
                pass

    fit_kwargs = dict(
        fit_preferential_flow=fit_preferential_flow,
        pref_open_rate_fixed=pref_open_rate_fixed,
        pref_tau_decay_fixed=pref_tau_decay_fixed,
        compute_ci=compute_ci,
    )
    n_workers = min(len(starts), os.cpu_count() or 1) if max_workers is None else int(max_workers)
    if n_workers < 1:
        raise ValueError(f"max_workers 必須 ≥ 1，收到 {max_workers}")

    if n_workers == 1:
        multi_results = []
        for i, p_init in enumerate(starts):
            if verbose:
                print(f"=== Multi-start fit {i+1}/{len(starts)} "
                      f"(k_init={p_init.k:.3e}, n_init={p_init.sat_rel_perm_exp:.3f}, "
                      f"tau_wet_init={_start_tau_wet_init(p_init):.1f}) ===")
            multi_results.append(_fit_one_start(i, p_init, csv_path, fit_kwargs, verbose))
    else:
        # 子行程以 verbose=False 執行：逐 stage 的 print 會在多行程間交錯；
        # stage timing 不受 verbose 影響，照常寫進各起點 info["stage_timings"]。
        if verbose:
            print(f"=== Multi-start: {len(starts)} starts on {n_workers} worker processes ===")
        by_idx: dict[int, dict] = {}
        with _single_thread_blas_env(), ProcessPoolExecutor(
            max_workers=n_workers, mp_context=mp.get_context("spawn"),
        ) as pool:
            futures = [
                pool.submit(_fit_one_start, i, p_init, csv_path, fit_kwargs, False)
                for i, p_init in enumerate(starts)
            ]
            for fut in as_completed(futures):
                r = fut.result()   # 子行程例外在此重拋，不吞錯
                by_idx[r["start_idx"]] = r
                if verbose:
                    print(f"  [done {len(by_idx)}/{len(starts)}] start {r['start_idx']}: "
                          f"chi2={r['chi2']:.4f}, k={r['k_fit']:.3e}, "
                          f"n={r['sat_rel_perm_exp_fit']:.3f}, tau_wet={r['tau_wet_s_fit']:.2f}, "
                          f"wall={r['info'].get('fit_wall_s', float('nan')):.0f}s")
        # 依起點 index 排序（非完成順序），使 winner 的 tie-break 與串行路徑相同。
        multi_results = [by_idx[i] for i in range(len(starts))]

    best = min(multi_results, key=lambda r: r["chi2"])
    if verbose:
        print("\n=== Multi-start summary ===")
        # 起點數直接印實際值：`starts` 可由呼叫端顯式傳入（測試/掃描會這樣做），
        # 這時「總數 − LHS 數」會是負的，印出來會誤導。
        print(f"  design: {len(multi_results)} starts"
              f" (LHS n={MULTI_START_LHS_N} seed={MULTI_START_SEED} + sibling warm-start)")
        for r in multi_results:
            tag = " <- winner" if r["start_idx"] == best["start_idx"] else ""
            print(f"  start {r['start_idx']}: k={r['k_fit']:.3e}, n={r['sat_rel_perm_exp_fit']:.3f}, "
                  f"tau_wet={r['tau_wet_s_fit']:.2f}, chi2={r['chi2']:.2f} "
                  f"(red {r['reduced_chi2']:.2f}){tag}")
        ks = [r["k_fit"] for r in multi_results]
        ns = [r["sat_rel_perm_exp_fit"] for r in multi_results]
        c2 = [r["chi2"] for r in multi_results]
        print(f"  k spread: {(max(ks)/min(ks)-1)*100:.1f}%, "
              f"sat_rel_perm_exp spread: {(max(ns)/min(ns)-1)*100:.1f}%")
        dof_best = int(best["info"].get("dof") or 1)
        print(f"  chi2 range: [{min(c2):.2f}, {max(c2):.2f}]  span {max(c2)-min(c2):.2f}"
              f"  (= {(max(c2)-min(c2))/max(dof_best, 1):.2f} reduced-chi2 units"
              f" at dof {dof_best})")

    best_info = best["info"]
    best_info["multi_start_results"] = [
        {k: v for k, v in r.items() if k not in ("params_fit", "info")}
        for r in multi_results
    ]
    best_info["multi_start_winner_idx"] = int(best["start_idx"])
    return best["params_fit"], best_info


def generate_measured_flow_fit_artifacts(
    csv_path: str | Path = DEFAULT_MEASURED_FLOW_CSV,
    plot_path: str | Path = DEFAULT_MEASURED_FLOW_FIT_PLOT,
    summary_path: str | Path = DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
    fit_preferential_flow: bool = True,
    pref_open_rate_fixed: float = DEFAULT_PREF_FLOW_OPEN_RATE_FIXED,
    pref_tau_decay_fixed: float = DEFAULT_PREF_FLOW_TAU_DECAY_FIXED,
    use_multi_start: bool = True,
    verbose: bool = True,
) -> tuple[V60Params, dict]:
    """
    產生專案展示用的量測流動擬合產物（summary CSV + comparison plot）。

    What:
      1. 對量測 `V_in(t)` / `V_out(t)` 執行 `fit_k_kbeta_from_flow_profile`
         （或 `fit_with_multi_start` 若 `use_multi_start=True`）
      2. 將結果寫成 showcase 使用的 summary CSV
      3. 輸出三張展示圖：measured-vs-model 對照圖、殘差時序圖、保水對照圖
         （檔名由 `plot_path` 的短 stem 推導：`…_flow_fit{,_residuals,_retention}.png`）

    Why:
      展示頁的 lead figure 與校準摘要應和目前的正式擬合流程保持同一套參數，
      避免 code path、圖檔名稱與 README 各自漂移。
      殘差與保水兩張圖由同一次 fit 一併輸出（F6，2026-09-24）：它們是
      `README.md` 與 benchmark 公開的產物路徑，若要另外手動產生，文件
      公佈的「跑這一行就有」就是假的。
      `use_multi_start=True`（預設）以 3× 成本換取 deterministic basin 選擇
      （參見 `fit_with_multi_start` docstring）。
    """
    if use_multi_start:
        params_fit, info = fit_with_multi_start(
            csv_path=csv_path,
            fit_preferential_flow=fit_preferential_flow,
            pref_open_rate_fixed=pref_open_rate_fixed,
            pref_tau_decay_fixed=pref_tau_decay_fixed,
            verbose=verbose,
        )
    else:
        params_fit, info = fit_k_kbeta_from_flow_profile(
            csv_path=csv_path,
            fit_preferential_flow=fit_preferential_flow,
            pref_open_rate_fixed=pref_open_rate_fixed,
            pref_tau_decay_fixed=pref_tau_decay_fixed,
            verbose=verbose,
        )
    save_flow_fit_summary_csv(summary_path, info)
    plot_flow_fit_comparison(info, save_as=str(plot_path))
    base = str(plot_path)[:-4] if str(plot_path).endswith(".png") else str(plot_path)
    plot_fit_residuals(info, save_as=f"{base}_residuals.png")
    plot_retention_comparison(info, save_as=f"{base}_retention.png")
    if info.get("thermal_video_server_n"):
        plot_thermal_video_check(info, save_as=f"{base[:-len('_flow_fit')] if base.endswith('_flow_fit') else base}"
                                               "_thermal_video_check.png")
    return params_fit, info


def fit_measured_benchmark(
    csv_path: str | Path = DEFAULT_MEASURED_FLOW_CSV,
    plot_path: str | Path = DEFAULT_MEASURED_FLOW_FIT_PLOT,
    summary_path: str | Path = DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
    fit_preferential_flow: bool = True,
    pref_open_rate_fixed: float = DEFAULT_PREF_FLOW_OPEN_RATE_FIXED,
    pref_tau_decay_fixed: float = DEFAULT_PREF_FLOW_TAU_DECAY_FIXED,
    verbose: bool = True,
) -> tuple[V60Params, dict]:
    """
    對專案的 measured benchmark case 執行正式校準並輸出展示產物。

    What:
        固定使用 `kinu29_light_20g_flow_profile.csv` 作為 benchmark case，
        跑 `k / k_beta / tau_lag + pref-flow(coeff) + server cooling` 校準，
        並輸出對應的 summary CSV 與 comparison plot。

    Why:
        需要一個穩定、可直接重跑的正式入口，讓 benchmark / regression /
        showcase 三者都引用同一套 calibrated artifact，而不是各自手動組命令。
    """
    return generate_measured_flow_fit_artifacts(
        csv_path=csv_path,
        plot_path=plot_path,
        summary_path=summary_path,
        fit_preferential_flow=fit_preferential_flow,
        pref_open_rate_fixed=pref_open_rate_fixed,
        pref_tau_decay_fixed=pref_tau_decay_fixed,
        verbose=verbose,
    )

# ─────────────────────────────────────────────────────────────────────────────
#  參數擬合（兩階段，利用因果解耦）
# ─────────────────────────────────────────────────────────────────────────────
def fit_brew_params(
    t_obs: np.ndarray,
    V_out_obs_ml: np.ndarray,
    TDS_final_gl: float,
    protocol: "PourProtocol",
    params_init: "V60Params | None" = None,
    verbose: bool = True,
) -> tuple["V60Params", dict]:
    """
    DEPRECATED 2026-05-02：legacy 兩階段參數擬合。

    What:
      Stage 1 — 從 V_out(t) 觀測序列擬合流體參數 (k, psi)。
      Stage 2 — 從最終杯中 TDS 擬合萃取參數 (k_ext_coef, max_EY)。

    Status:
      此函式仍動 `k_ext_coef`（已被棄用），但主 ODE 路徑改用 `k_ext_fast_coef` /
      `k_ext_slow_coef`，因此本流程的 stage 2 已**對 EY/TDS 預測無實質作用**。
      新程式碼應使用 `fit_k_kbeta_from_flow_profile`（含 measured Brix → TDS
      stage 7 + multi-start wrapper）。

    Why kept:
      AGENTS.md §2「能刪掉的程式碼才是好設計」與 backward compat 之間取折衷：
      留作 historical reference 與 reduced-order single-pool baseline 對照工具。
      下次萃取線整理時將與 `k_ext_coef` 一同移除。
    """
    import warnings
    warnings.warn(
        "fit_brew_params is deprecated since 2026-05-02; use "
        "fit_k_kbeta_from_flow_profile (multi-start + stage 7 TDS fit) instead. "
        "This legacy two-stage fit operates on the deprecated single-pool "
        "k_ext_coef which is no longer in the main extraction ODE path.",
        DeprecationWarning,
        stacklevel=2,
    )
    if params_init is None:
        params_init = V60Params()

    # ── Stage 1：擬合流體參數 k, psi ──────────────────────────────────────────
    # 目標：最小化 V_out(t) 的均方誤差（log 空間優化，因參數跨越多個數量級）
    def _flow_residual(log_x: np.ndarray) -> float:
        k_try   = 10.0 ** log_x[0]
        psi_try = 10.0 ** log_x[1]
        p = dataclasses.replace(params_init, k=k_try, psi=psi_try)
        res = simulate_brew(p, protocol, t_end=float(t_obs[-1]) + 10, n_eval=500)
        # 內插模型預測值至觀測時間點
        interp = interp1d(res["t"], res["v_out_ml"], kind="linear",
                          bounds_error=False, fill_value="extrapolate")
        V_pred = interp(t_obs)
        rmse = float(np.sqrt(np.mean((V_pred - V_out_obs_ml) ** 2)))
        return rmse

    x0_s1 = np.array([np.log10(params_init.k), np.log10(params_init.psi)])
    bounds_s1 = [(-13, -9), (-8, -4)]  # log10 範圍

    if verbose:
        print("  [Stage 1] 擬合流體參數 k, psi...")

    res1 = minimize(
        _flow_residual, x0_s1,
        method="Nelder-Mead",
        bounds=bounds_s1,
        options={"xatol": 0.01, "fatol": 0.1, "maxiter": 300, "disp": False},
    )
    k_fit   = 10.0 ** res1.x[0]
    psi_fit = 10.0 ** res1.x[1]

    params_s1 = dataclasses.replace(params_init, k=k_fit, psi=psi_fit)

    if verbose:
        print(f"    k   = {k_fit:.3e}  (初始: {params_init.k:.3e})")
        print(f"    psi = {psi_fit:.3e}  (初始: {params_init.psi:.3e})")
        print(f"    V_out RMSE = {res1.fun:.2f} mL")

    # ── Stage 2：擬合萃取參數 k_ext_coef, max_EY ─────────────────────────────
    # 固定流體參數，只擬合化學參數使 TDS_final 吻合
    def _chem_residual(log_x: np.ndarray) -> float:
        kext_try   = 10.0 ** log_x[0]
        max_ey_try = float(np.clip(10.0 ** log_x[1], 0.10, 0.40))
        p = dataclasses.replace(params_s1, k_ext_coef=kext_try, max_EY=max_ey_try)
        res = simulate_brew(p, protocol, t_end=float(t_obs[-1]) + 30, n_eval=800)
        # 使用模擬結束時的 TDS（最後非零點）
        tds_arr = res["TDS_gl"]
        last_valid = tds_arr[tds_arr > 0]
        tds_pred = float(last_valid[-1]) if len(last_valid) > 0 else 0.0
        return (tds_pred - TDS_final_gl) ** 2

    x0_s2 = np.array([
        np.log10(params_s1.k_ext_coef),
        np.log10(params_s1.max_EY),
    ])
    bounds_s2 = [(-9, -5), (-1.3, -0.4)]  # log10(k_ext_coef), log10(max_EY)

    if verbose:
        print(f"  [Stage 2] 擬合萃取參數，目標 TDS = {TDS_final_gl:.2f} g/L...")

    res2 = minimize(
        _chem_residual, x0_s2,
        method="Nelder-Mead",
        options={"xatol": 0.01, "fatol": 1e-4, "maxiter": 300, "disp": False},
    )
    kext_fit   = 10.0 ** res2.x[0]
    max_ey_fit = float(np.clip(10.0 ** res2.x[1], 0.10, 0.40))

    params_fit = dataclasses.replace(params_s1, k_ext_coef=kext_fit, max_EY=max_ey_fit)

    # 驗證：用最終參數跑一次完整模擬
    res_final = simulate_brew(params_fit, protocol, t_end=float(t_obs[-1]) + 30, n_eval=800)
    tds_arr   = res_final["TDS_gl"]
    last_valid = tds_arr[tds_arr > 0]
    tds_pred   = float(last_valid[-1]) if len(last_valid) > 0 else 0.0
    ey_pred    = float(res_final["EY_cup_pct"][-1])

    if verbose:
        print(f"    k_ext_coef = {kext_fit:.3e}  (初始: {params_init.k_ext_coef:.3e})")
        print(f"    max_EY     = {max_ey_fit:.3f}  (初始: {params_init.max_EY:.3f})")
        print(f"    TDS 預測   = {tds_pred:.2f} g/L  (目標: {TDS_final_gl:.2f} g/L)")
        print(f"    EY 預測    = {ey_pred:.1f}%")

    info = {
        "stage1_res": res1,
        "stage2_res": res2,
        "TDS_pred":   tds_pred,
        "EY_pred":    ey_pred,
        "sim_final":  res_final,
    }
    return params_fit, info


def demo_fitting(protocol: "PourProtocol | None" = None) -> None:
    """
    參數擬合示範：用「真實」參數產生合成資料，加入量測雜訊，
    再從雜訊資料反推參數，驗證兩階段擬合的恢復能力。

    Why:
      在沒有真實量測數據時，合成資料驗證是判斷擬合演算法
      是否可識別（identifiable）的必要步驟。
    """
    if protocol is None:
        protocol = PourProtocol.standard_v60()

    # ── 真實參數（產生合成觀測）────────────────────────────────────────────────
    true_params = V60Params(
        k          = 1.5e-11,
        psi        = 3.0e-6,
        k_ext_coef = 0.8e-7,
        max_EY     = 0.24,
    )

    print("\n=== 參數擬合示範（合成資料驗證）===")
    print(f"  真實參數：k={true_params.k:.2e}, psi={true_params.psi:.2e}, "
          f"k_ext={true_params.k_ext_coef:.2e}, max_EY={true_params.max_EY:.2f}")

    # ── 產生「量測」資料（含白雜訊）──────────────────────────────────────────
    res_true = simulate_brew(true_params, protocol, t_end=180, n_eval=1000)
    rng = np.random.default_rng(42)

    # 每 15 s 取一個 V_out 樣本，加 ±2 mL 量測雜訊
    t_sample = np.arange(30, 301, 15, dtype=float)
    interp_Vout = interp1d(res_true["t"], res_true["v_out_ml"],
                           kind="linear", bounds_error=False, fill_value="extrapolate")
    V_out_noisy = interp_Vout(t_sample) + rng.normal(0, 2.0, len(t_sample))
    V_out_noisy = np.clip(V_out_noisy, 0, None)

    # 最終 TDS 加 ±0.2 g/L 雜訊
    tds_arr   = res_true["TDS_gl"]
    last_valid = tds_arr[tds_arr > 0]
    TDS_true   = float(last_valid[-1]) if len(last_valid) > 0 else 10.0
    TDS_noisy  = TDS_true + rng.normal(0, 0.2)

    print(f"  合成 TDS（含雜訊）：{TDS_noisy:.2f} g/L  (真實: {TDS_true:.2f} g/L)")

    # ── 從雜訊資料擬合（初始猜測用預設值）───────────────────────────────────
    init_params = V60Params()  # 故意從錯誤起點出發
    print(f"  初始猜測：k={init_params.k:.2e}, psi={init_params.psi:.2e}, "
          f"k_ext={init_params.k_ext_coef:.2e}, max_EY={init_params.max_EY:.2f}")

    fitted_params, info = fit_brew_params(
        t_obs        = t_sample,
        V_out_obs_ml = V_out_noisy,
        TDS_final_gl = TDS_noisy,
        protocol     = protocol,
        params_init  = init_params,
        verbose      = True,
    )

    # ── 結果比較 ──────────────────────────────────────────────────────────────
    print("\n  ┌────────────────────────────────────────────────┐")
    print("  │              參數恢復結果對比                    │")
    print("  ├──────────────┬──────────────┬──────────────────┤")
    print("  │   參數       │   真實值     │   擬合值         │")
    print("  ├──────────────┼──────────────┼──────────────────┤")
    pairs = [
        ("k  [m²]",      true_params.k,          fitted_params.k,          "{:.2e}"),
        ("psi [m²/s]",   true_params.psi,         fitted_params.psi,        "{:.2e}"),
        ("k_ext [m³/s]", true_params.k_ext_coef,  fitted_params.k_ext_coef, "{:.2e}"),
        ("max_EY",       true_params.max_EY,       fitted_params.max_EY,     "{:.3f}"),
    ]
    for name, true_val, fit_val, fmt in pairs:
        err_pct = abs(fit_val - true_val) / abs(true_val) * 100
        print(f"  │ {name:<12} │ {fmt.format(true_val):>12} │ {fmt.format(fit_val):>12}  ({err_pct:5.1f}%) │")
    print("  └──────────────┴──────────────┴──────────────────┘")

    # ── 視覺化：擬合曲線 vs 合成觀測 vs 真實曲線 ─────────────────────────────
    res_fit = info["sim_final"]
    # 延伸真實模擬至相同時長
    res_true_ext = simulate_brew(true_params, protocol, t_end=330, n_eval=800)

    fig, axes = plt.subplots(1, 2, figsize=(12, 5))
    fig.suptitle("Parameter Fitting Demo — Synthetic Data Validation", fontsize=12)

    # 左圖：V_out(t)
    ax = axes[0]
    ax.plot(res_true_ext["t"], res_true_ext["v_out_ml"],
            "k-", lw=2, label="True simulation")
    ax.scatter(t_sample, V_out_noisy,
               color="red", s=30, zorder=5, label="Noisy observations")
    ax.plot(res_fit["t"], res_fit["v_out_ml"],
            "b--", lw=2, label="Fitted model")
    ax.set_xlabel("Time [s]")
    ax.set_ylabel("Cumulative Outflow [mL]")
    ax.set_title("Flow Fit (Stage 1)")
    ax.legend(fontsize=9)
    ax.grid(alpha=0.3)

    # 右圖：TDS(t)
    ax = axes[1]
    ax.plot(res_true_ext["t"], res_true_ext["TDS_gl"],
            "k-", lw=2, label="True TDS")
    ax.axhline(TDS_noisy, color="red", ls=":", lw=1.5, label=f"Measured TDS = {TDS_noisy:.2f} g/L")
    ax.plot(res_fit["t"], res_fit["TDS_gl"],
            "b--", lw=2, label="Fitted TDS")
    ax.set_xlabel("Time [s]")
    ax.set_ylabel("TDS [g/L]")
    ax.set_title("TDS Fit (Stage 2)")
    ax.legend(fontsize=9)
    ax.grid(alpha=0.3)

    plt.tight_layout()
    fname = "v60_fitting_demo.png"
    plt.savefig(fname, dpi=150, bbox_inches="tight")
    print(f"\n擬合示範圖已儲存至 {fname}")
