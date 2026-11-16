"""Measured case 的準備、觀測比較與唯一 χ² 評估。

What: 從固定量測規則建立 case，評估參數組並回傳完整診斷與 provenance。
Why: fitting、benchmark 與 identifiability 必須跨越相同 seam，無須依賴最佳化或繪圖。
"""

import warnings
from pathlib import Path

import numpy as np

from .params import V60Params, PourProtocol
from .core import simulate_brew
from .measured_io import (
    MEASURED_AMBIENT_TEMP_C, MEASURED_VESSEL_EQUIV_ML,
    MEASURED_PAPER_HOLDUP_ML, SERVER_PROBE_IMMERSION_ML, load_flow_profile_csv,
)
from .preprocess import format_corrections, preprocess_flow_profile
from .observation import (
    level_stop_time, mixed_cup_temperature_C, model_level_stop_time,
    observed_stop_time_from_layer, apply_outflow_lag,
)
from .calibration_state import KBETA_PRIOR_SIGMA_DEX
from .fit_config import (
    MEASUREMENT_SIGMA,
    VIDEO_FIT_STRIDE_S,
    WHITENESS_SUBSET_SIGMA_MAX_ML,
    THERMO_BREAK_WINDOW_S,
    THERMO_BREAK_DROP_C,
    SERVER_SERIES_MIN_V_ML,
    OUTFLOW_PROBE_WETTING_S,
    OUTFLOW_SERIES_MIN_Q_MLPS,
    SERVER_ENERGY_CLOSURE_TOL_ML,
    OUTFLOW_TEMP_SERIES_IN_CHI2,
    SOLVER_FINE,
    U_LIQUID_DRIPPER_PRIOR_W_M2K,
    U_LIQUID_DRIPPER_PRIOR_SIGMA_DEX,
    SAT_REL_PERM_EXP_PRIOR,
    SAT_REL_PERM_EXP_PRIOR_SIGMA_DEX,
    CLIP_ACTIVE_FRACTION_MAX,
    CLIP_PENALTY_CHI2,
    EXTRACTION_FIT_PRIORS,
    DEFAULT_LIVE_PARAM_COUNT,
)


def residual_diagnostics(residuals: np.ndarray) -> dict:
    """
    殘差序列的結構性檢定（自相關 / Durbin-Watson / runs test）。

    What:
        回傳 `lag1`（lag-1 自相關）、`durbin_watson`、`runs_z`。

    Why:
        χ² 只回答「殘差有多大」，不回答「殘差是不是白噪音」。AUD-1-6 實測
        V 殘差 lag-1 = 0.914、DW = 0.169、runs z = −3.89，代表殘差是**結構誤差**
        而非量測噪音——此時再壓低 RMSE 只是在用參數描一條系統性偏掉的曲線。
        這三個數是 benchmark gate 的一部分，而不是事後才看的附註。

        判讀：白噪音 → lag1 ≈ 0、DW ≈ 2、|runs_z| < 2。
        DW < 1 或 lag1 > 0.5 代表正自相關（模型在某段一路偏同一邊）。
    """
    r = np.asarray(residuals, dtype=float)
    n = r.size
    out = {"lag1": float("nan"), "durbin_watson": float("nan"), "runs_z": float("nan")}
    if n < 3:
        return out

    r_c = r - float(np.mean(r))
    denom = float(np.sum(r_c ** 2))
    if denom > 1e-30:
        out["lag1"] = float(np.sum(r_c[1:] * r_c[:-1]) / denom)
        out["durbin_watson"] = float(np.sum(np.diff(r) ** 2) / denom)

    # Wald–Wolfowitz runs test（以中位數為分界，避免被離群值拉偏）
    med = float(np.median(r))
    signs = np.sign(r - med)
    signs = signs[signs != 0.0]
    n_pos = int(np.sum(signs > 0))
    n_neg = int(np.sum(signs < 0))
    n_tot = n_pos + n_neg
    if n_pos > 0 and n_neg > 0 and n_tot > 1:
        runs = 1 + int(np.sum(signs[1:] != signs[:-1]))
        mu = 2.0 * n_pos * n_neg / n_tot + 1.0
        var = (2.0 * n_pos * n_neg * (2.0 * n_pos * n_neg - n_tot)) / (n_tot ** 2 * (n_tot - 1.0))
        if var > 1e-30:
            out["runs_z"] = float((runs - mu) / np.sqrt(var))
    return out


def _stride_mask(t_s: np.ndarray, stride_s: float) -> np.ndarray:
    """時間落在 `stride_s` 整數倍（±1e-6 s）上的列。"""
    t = np.asarray(t_s, dtype=float)
    r = np.mod(t, float(stride_s))
    return (r < 1e-6) | (float(stride_s) - r < 1e-6)


def server_energy_closure_c_eff_ml(
    *,
    t_full: np.ndarray,
    v_out_full: np.ndarray,
    server_obs: np.ndarray,
    outflow_obs: np.ndarray,
    ambient_temp_C: float,
) -> np.ndarray:
    """
    純量測的分享壺有效熱容 C_eff(t) [mL 水當量]（F11）。

    What: C_eff = (Σ ΔV_obs·(T_out,obs − T_amb) − V_obs·θ) / θ，θ = T_srv,obs − T_amb。
          出水口探頭潤濕前（t < OUTFLOW_PROBE_WETTING_S）的讀值以其後 10 s 的中位數代替。
    Why:  瞬混 + 全額容器熱容的 server 節點成立時，C_eff 應等於容器常數；它是與模型參數
          無關的觀測算子適用性檢查（見 `SERVER_SERIES_MIN_V_ML`、`SERVER_ENERGY_CLOSURE_TOL_ML`）。
    """
    t = np.asarray(t_full, dtype=float)
    to = np.asarray(outflow_obs, dtype=float).copy()
    wet = float(OUTFLOW_PROBE_WETTING_S)
    ref = to[(t >= wet) & (t <= wet + 10.0) & np.isfinite(to)]
    to[t < wet] = float(np.median(ref)) if ref.size else np.nan
    to = np.where(np.isfinite(to), to, np.nan)
    to = np.interp(t, t[np.isfinite(to)], to[np.isfinite(to)]) if np.any(np.isfinite(to)) else to
    v = np.asarray(v_out_full, dtype=float)
    dv = np.clip(np.diff(v, prepend=0.0), 0.0, None)
    h = np.cumsum(dv * (to - float(ambient_temp_C)))
    theta = np.asarray(server_obs, dtype=float) - float(ambient_temp_C)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(theta > 1.0, (h - v * theta) / theta, np.nan)


def _thermal_series_masks(
    *,
    t_full: np.ndarray,
    v_out_full: np.ndarray,
    level_ok_full: np.ndarray,
    sel: np.ndarray,
    server_obs: np.ndarray | None,
    outflow_obs: np.ndarray | None,
    temp_flag: list[str] | None,
    stop_flow_time_s: float,
    video_id: str,
    ambient_temp_C: float = MEASURED_AMBIENT_TEMP_C,
    vessel_equivalent_ml: float = MEASURED_VESSEL_EQUIV_ML,
) -> dict:
    """
    影片熱時序進 χ² 的觀測點（F11）；只依量測決定，與參數無關。

    What:
        回傳完整 1 s 格點上的布林遮罩：
          `server_series_mask_full`  = stride 格點 ∧ 液位可見 ∧ V_obs ≥ V_immersion
                                       ∧ V_obs ≥ SERVER_SERIES_MIN_V_ML ∧ 上行無旗標 ∧ 有讀值
          `outflow_series_mask_full` = stride 格點 ∧ 液位可見 ∧ t ≥ OUTFLOW_PROBE_WETTING_S
                                       ∧ t ≤ 目視停流 ∧ q_obs ≥ OUTFLOW_SERIES_MIN_Q_MLPS
                                       ∧ 下行無旗標 ∧ 有讀值
        以及各條件單獨排除的點數（稽核用）與 `v_immersion_ml`。
        分享壺溫時序再過一道逐案 QC（量測能量閉合，`SERVER_ENERGY_CLOSURE_TOL_ML`）：
        不過 → 整條時序排除、`server_series_qc = "server_probe_not_mixed_mean"`。
        沒有溫度時序（紀錄表 case）→ 兩個遮罩皆為全 False、`v_immersion_ml = None`。
    Why:
        探頭浸沒前讀的不是液溫（`measured_io.SERVER_PROBE_IMMERSION_ML`）；
        容器熱容未完全耦合前 server 節點不適用（`SERVER_SERIES_MIN_V_ML`）；
        出水口探頭只有在連續出流時才讀到流出液溫；鬼影格誤差重尾（`MEASUREMENT_SIGMA`）。
        有溫度時序卻查不到 V_immersion → raise（Fail Fast：不得默默收進浸沒前的點）。
    """
    n = t_full.size
    empty = np.zeros(n, dtype=bool)
    out = {"server_series_mask_full": empty, "outflow_series_mask_full": empty.copy(),
           "v_immersion_ml": None, "server_series_excluded": {}, "outflow_series_excluded": {},
           "server_series_qc": "no_series", "server_energy_closure_c_eff_ml": None}
    if server_obs is None or outflow_obs is None:
        return out
    if video_id not in SERVER_PROBE_IMMERSION_ML:
        raise ValueError(f"影片 `{video_id}` 有分享壺溫時序，但 `SERVER_PROBE_IMMERSION_ML` 沒有它的 "
                         "V_immersion；請先由錄影判定探頭浸沒液量（見 measured_io 該常數的 Why）")
    v_imm = float(SERVER_PROBE_IMMERSION_ML[video_id])
    level_ok = np.asarray(level_ok_full, dtype=bool)
    v_obs = np.asarray(v_out_full, dtype=float)
    base = np.asarray(sel, dtype=bool) & level_ok

    srv_cond = {
        "below_immersion": v_obs >= v_imm,
        "vessel_not_coupled": v_obs >= float(SERVER_SERIES_MIN_V_ML),
        "lcd_flag": _channel_unflagged(temp_flag, "U", n),
        "no_reading": np.isfinite(server_obs),
    }
    # 量測出流率：±2 s 中央差分（窗寬 4 s < stride 5 s → 相鄰取樣點的差分窗不重疊）。
    q_obs = np.full(n, np.nan)
    if n > 4:
        q_obs[2:-2] = (v_obs[4:] - v_obs[:-4]) / np.maximum(t_full[4:] - t_full[:-4], 1e-9)
    out_cond = {
        "probe_wetting": t_full >= float(OUTFLOW_PROBE_WETTING_S),
        "after_stop": t_full <= float(stop_flow_time_s),
        "low_outflow": np.nan_to_num(q_obs, nan=0.0) >= float(OUTFLOW_SERIES_MIN_Q_MLPS),
        "lcd_flag": _channel_unflagged(temp_flag, "L", n),
        "no_reading": np.isfinite(outflow_obs),
    }

    def _combine(cond: dict) -> tuple[np.ndarray, dict]:
        m = base.copy()
        excluded = {}
        for name, c in cond.items():
            excluded[name] = int(np.sum(m & ~c))   # 依序套用：該條件新排除的點數
            m &= c
        return m, excluded

    out["server_series_mask_full"], out["server_series_excluded"] = _combine(srv_cond)
    out["outflow_series_mask_full"], out["outflow_series_excluded"] = _combine(out_cond)
    out["v_immersion_ml"] = v_imm

    # ── 逐案 QC：探頭讀值是否滿足瞬混節點的量測能量閉合（見 SERVER_ENERGY_CLOSURE_TOL_ML）──
    c_eff = server_energy_closure_c_eff_ml(
        t_full=t_full, v_out_full=v_obs, server_obs=server_obs, outflow_obs=outflow_obs,
        ambient_temp_C=ambient_temp_C)
    m_srv = out["server_series_mask_full"]
    c_med = float(np.median(c_eff[m_srv])) if np.any(m_srv) else float("nan")
    out["server_energy_closure_c_eff_ml"] = c_med
    out["server_series_qc"] = "ok"
    if np.isfinite(c_med) and abs(c_med - float(vessel_equivalent_ml)) > float(SERVER_ENERGY_CLOSURE_TOL_ML):
        out["server_series_excluded"]["energy_closure"] = int(m_srv.sum())
        out["server_series_mask_full"] = np.zeros(n, dtype=bool)
        out["server_series_qc"] = "server_probe_not_mixed_mean"
    out["q_obs_centered_full_mlps"] = q_obs
    return out


def prepare_measured_case(
    csv_path: str | Path,
    *,
    preprocess: bool = True,
    source: str = "auto",
) -> dict:
    """
    把一個 measured flow case 整理成 χ² 評估所需的固定輸入。

    What:
        載入 CSV、重建 `PourProtocol`、算好觀測遮罩與區間流速，回傳一個
        與參數無關的 case bundle。

    Why:
        同一個 case 在一次 fit 中會被評估數百次；把「與參數無關的部分」抽出來
        只做一次，同時讓 `evaluate_measured_flow_fit` 與 fit 主流程的 loss
        吃**完全同一份**前處理（消除舊版兩處各寫一遍的雙實作）。

    `preprocess`（F9，預設 True）：
        走 `preprocess.preprocess_flow_profile` 的量測預處理（時間基準換算、注水率
        上限重建、秤/量筒單調化、讀取時刻 σ 傳播）。注水協議改由預處理的
        `pour_knots` 建立（含重建插入的注水起點）。`False` 只供前後對照與回歸測試：
        它重現 F9 前的行為（raw 注水曲線 + 常數 σ_V + 不換算時間基準）。

    `source`（F10）：傳給 `load_flow_profile_csv`；預設影片版優先，`"log"` 強制紀錄表。

    影片版的觀測抽樣（F10）：
        注水協議、停流時刻、杯溫讀取時刻都用完整 1 s 資料；**χ² 的觀測列**只取
        `VIDEO_FIT_STRIDE_S` 格點（見該常數的 Why）。完整 1 s 序列以 `*_full` 鍵保留，
        供診斷與作圖；`t_obs` 等鍵一律是進 χ² 的抽樣序列。
    """
    raw = load_flow_profile_csv(csv_path, source=source)
    if preprocess:
        prof = preprocess_flow_profile(raw, sigma_v_ml=MEASUREMENT_SIGMA["v_out_ml"])
        pour_knots = prof["pour_knots"]
        sigma_v_full = np.asarray(prof["sigma_v_ml"], dtype=float)
    else:
        prof = raw
        pour_knots = None
        sigma_v_full = np.full(len(raw["t_s"]), MEASUREMENT_SIGMA["v_out_ml"], dtype=float)
    meta = prof["meta"]
    t_full = np.asarray(prof["t_s"], dtype=float)
    v_in_full = np.maximum.accumulate(np.asarray(prof["v_in_ml"], dtype=float))
    v_out_full = np.asarray(prof["v_out_ml"], dtype=float)
    retained_full = np.asarray(prof["retained_mass_g"], dtype=float)
    fit_mask_full = np.asarray(prof["use_for_fit"], dtype=bool)
    if pour_knots is None:
        pour_knots = list(zip(t_full, v_in_full))

    is_video = raw["profile_source"] == "video"
    protocol = PourProtocol.from_cumulative_profile(pour_knots)
    # F12a：停流觀測算子。影片 case = 液位運算子（與 build_profile 同一函式、同一常數、
    # 同一有效格點）；紀錄表 case = 目視最後一滴（CSV 的 flow_stop_visual 列，模型端 q 門檻）。
    stop_csv_s = float(prof["stop_flow_time_s"])
    if is_video:
        stop_operator = "level"
        stop_obs_s = level_stop_time(t_full, v_out_full, fit_mask_full, protocol.last_pour_end())
    else:
        stop_operator = "q_threshold"
        stop_obs_s = stop_csv_s
    level_visible_full = np.asarray(prof.get("level_visible", fit_mask_full), dtype=bool)
    dripper_removed_s = prof.get("dripper_removed_time_s")
    # 出水口探頭讀到出流的窗止於濾杯移開（有標註時）；否則止於停流觀測。
    outflow_end_s = float(dripper_removed_s) if dripper_removed_s is not None else stop_obs_s
    stride_s = float(VIDEO_FIT_STRIDE_S) if is_video else None
    sel = _stride_mask(t_full, stride_s) if is_video else np.ones(t_full.size, dtype=bool)
    t_obs = t_full[sel]
    fit_mask = fit_mask_full[sel]
    dt_obs = np.diff(t_obs)
    v_out_obs = v_out_full[sel]

    def _temp(key: str) -> np.ndarray | None:
        val = prof.get(key)
        return None if val is None else np.asarray(val, dtype=float)

    # F11：影片熱時序進 χ² 的觀測點（量測決定的遮罩；紀錄表 case 為全 False）。
    server_obs_full = _temp("server_temp_C")
    outflow_obs_full = _temp("outflow_temp_C")
    thermal = _thermal_series_masks(
        t_full=t_full,
        v_out_full=v_out_full,
        level_ok_full=level_visible_full,
        sel=sel,
        server_obs=server_obs_full,
        outflow_obs=outflow_obs_full,
        temp_flag=prof.get("temp_flag"),
        stop_flow_time_s=outflow_end_s,
        video_id=str(raw.get("video_id", "")),
        ambient_temp_C=float(meta.get("ambient_temp_C", MEASURED_AMBIENT_TEMP_C)),
    )
    quality_flags = list(prof.get("data_quality_flags", []))
    if thermal["server_series_qc"] == "server_probe_not_mixed_mean":
        quality_flags.append("server_probe_not_mixed_mean")
    m_srv = thermal["server_series_mask_full"]
    m_out = thermal["outflow_series_mask_full"] if OUTFLOW_TEMP_SERIES_IN_CHI2 else np.zeros_like(m_srv)

    # 杯中最終量測（TDS 分母與 stage 7 水力自洽 guard 的比較點）。
    # What：完整 1 s 序列中最後一個 use_for_fit 列。
    # Why：TDS 樣本代表濾杯移開前進杯的全部液體；移開後的液位列已判定為擾動
    #      （F12a，use_for_fit=0），不得當最終量測。取完整序列而非 stride 子序列，
    #      是為了最接近移開時刻。紀錄表 case 末列即 fit 點，結果不變。
    i_final = int(np.flatnonzero(fit_mask_full)[-1])

    return {
        "csv_path": str(csv_path),
        "prof": prof,
        "raw_prof": raw,
        "t_final_obs_s": float(t_full[i_final]),
        "v_out_final_obs_ml": float(v_out_full[i_final]),
        "meta": meta,
        "t_obs": t_obs,
        "v_in_obs": v_in_full[sel],
        "v_out_obs": v_out_obs,
        "retained_obs": retained_full[sel],
        "retention_basis": prof.get("retention_basis", "measured"),
        "data_quality_flags": quality_flags,
        "fit_mask": fit_mask,
        "obs_interval_mask": fit_mask[1:] & fit_mask[:-1],
        "dt_obs": dt_obs,
        "q_obs_mlps": np.diff(v_out_obs) / np.maximum(dt_obs, 1e-12),
        # 逐點 V_out σ（F9 規則 4）；preprocess=False 時為常數 σ_V（舊行為）。
        "sigma_v_obs_ml": sigma_v_full[sel],
        # ── F10：來源、時間基準與完整 1 s 序列（診斷 / 作圖；不進 χ²）──────
        "profile_source": raw["profile_source"],
        "profile_path": raw["profile_path"],
        "video_id": raw.get("video_id", ""),
        "time_base": raw["time_base"],
        "scale_timer_rate_applied": prof.get("scale_timer_rate_applied", 1.0) if preprocess else 1.0,
        "reading_time_sigma_s": prof.get("reading_time_sigma_s") if preprocess else None,
        "fit_stride_s": stride_s,
        "final_coffee_temp_source": raw.get("final_coffee_temp_source", "log_meta"),
        "t_obs_full": t_full,
        "v_in_obs_full": v_in_full,
        "v_out_obs_full": v_out_full,
        "retained_obs_full": retained_full,
        "fit_mask_full": fit_mask_full,
        "sigma_v_obs_full_ml": sigma_v_full,
        "server_temp_obs_C": server_obs_full,
        "outflow_temp_obs_C": outflow_obs_full,
        "temp_flag": prof.get("temp_flag"),
        # F11：進 χ² 的熱時序（stride 格點上、量測決定的子集）。空陣列 = 該項不存在。
        "server_series_t": t_full[m_srv],
        "server_series_obs_C": (server_obs_full[m_srv] if server_obs_full is not None
                                else np.zeros(0)),
        "outflow_series_t": t_full[m_out],
        "outflow_series_obs_C": (outflow_obs_full[m_out] if outflow_obs_full is not None
                                 else np.zeros(0)),
        "server_series_mask_full": m_srv,
        "outflow_series_mask_full": m_out,
        "outflow_series_candidate_mask_full": thermal["outflow_series_mask_full"],
        "server_series_excluded": thermal["server_series_excluded"],
        "outflow_series_excluded": thermal["outflow_series_excluded"],
        "v_immersion_ml": thermal["v_immersion_ml"],
        "server_series_qc": thermal["server_series_qc"],
        "server_energy_closure_c_eff_ml": thermal["server_energy_closure_c_eff_ml"],
        "preprocessed": bool(preprocess),
        "preprocess_corrections": format_corrections(prof.get("corrections", [])),
        "max_pour_rate_g_s": prof.get("max_pour_rate_g_s"),
        "stop_flow_time_s": float(stop_obs_s),
        "stop_operator": stop_operator,
        "stop_flow_time_csv_s": stop_csv_s,
        "stop_level_valid_full": fit_mask_full,
        "dripper_removed_time_s": dripper_removed_s,
        "outflow_obs_end_s": outflow_end_s,
        "level_visible_full": level_visible_full,
        "final_cup_temp_C": prof["final_cup_temp_C"],
        "final_temp_read_time_s": float(prof["final_temp_read_time_s"]),
        "final_tds_gl": prof.get("final_tds_gl"),
        "ambient_temp_C": float(meta.get("ambient_temp_C", MEASURED_AMBIENT_TEMP_C)),
        "protocol": protocol,
        "t_end": max(float(t_full[-1]) + 30.0, 180.0),
    }


def evaluate_case(
    case: dict,
    params_try: V60Params,
    tau_lag_s: float,
    *,
    vessel_equivalent_ml: float | None,
    solver: dict,
    k_beta_prior_psd: float | None = None,
    n_fit_params: int = DEFAULT_LIVE_PARAM_COUNT,
    keep_sim: bool = True,
) -> dict:
    """
    以量測 σ 正規化的 χ²，是本專案**唯一**的擬合目標函數。

    What:
        χ² = Σ_i ((v_pred_i − v_obs_i)/σ_V)²
           + ((stop_model − stop_obs)/σ_stop)²
           + ((T_model(t_read) − T_obs)/σ_T)²              （無分享壺溫時序時）
           + Σ_i ((T_srv_model(t_i) − T_srv_obs(t_i))/σ_Ts)²  （有時序時，取代上一項；F11）
           + ((M_ext_pred − TDS_obs·V_out_obs)/σ_Mext)²
           + Σ_j ((ret_pred_j − ret_obs_j)/σ_ret)²
           + ((log₁₀k_beta − log₁₀k_beta_prior)/σ_kβ)²
           + ((log₁₀U − log₁₀U_prior)/σ_U)²
           + ((log₁₀n_Corey − log₁₀n_prior)/σ_n)²

        其中
        `ret_pred = sim.retained_ml + obs_layer.v_hold_ml + V_paper·w_wet`
        （模型保水必須含觀測層的出口暫存與濾紙/杯壁潤濕，見
        `measured_io.MEASURED_PAPER_HOLDUP_ML`），
        TDS 以**質量**比較（σ_Mext = σ_TDS × V_out_obs[L]）。

    Why（相對舊 loss 的四項結構變更）：
        1. **移除 velocity 項**。`q = ΔV/Δt`，其 RMSE 是 V 殘差差分的 L2 罰，
           不是獨立觀測（AUD-4 機器精度驗證）。它唯一的效果是懲罰殘差的
           高頻變化，於是把 τ_lag 撐到網格上界 2.0 s 去把曲線抹平。
        2. **移除 phys_penalty**。其區間與 optimizer bounds 相同 → 恆為 0。
        3. **TDS 改以質量比較**。舊版 `TDS_pred = M_ext/V_out_model`，當 V_out
           高估 9% 時 stage 7 會調萃取參數去補水力誤差（AGENTS.md §6 禁止）。
           改比質量後，分母來自量測，萃取端只為 `M_extracted` 負責。
        4. **retention 項的歷程**。F4 曾把保水時序加進 χ²，理由是「床內 hold-up
           時序在 loss 中完全簡併」。F6b 的資料檢核推翻了這條理由的前提：
           量測端的 `retained_mass_g` 逐列等於 `poured − drained`，因此該項是
           V_out 殘差的線性重排，**不提供新資訊，只造成雙重計入**（見
           `MEASUREMENT_SIGMA` 的 Why）。F6b 起把它移出 loss、保留為診斷。
           原本要靠它打開的 `(k, τ_wet)` ridge，改由 `tau_wet` 對停流時刻與
           drawdown 段 V_out 曲率的影響來約束；若日後有 dripper 淨重時序這條
           真正獨立的觀測，應把它以自己的 σ 加回來。

    回傳的 `total_loss` 鍵保留為向後相容 alias，但**語意已變**：
        舊 = 五項加權混合單位量；新 = χ²（無因次）。任何以絕對數值比較新舊
        loss 的腳本都會失效，這是刻意的。
    """
    t_obs = case["t_obs"]
    v_out_obs = case["v_out_obs"]
    fit_mask = case["fit_mask"]
    dt_obs = case["dt_obs"]
    ambient_temp_C = case["ambient_temp_C"]
    vessel_eq = 0.0 if vessel_equivalent_ml is None else float(vessel_equivalent_ml)

    sim = simulate_brew(
        params_try,
        case["protocol"],
        t_end=case["t_end"],
        n_eval=int(solver["n_eval"]),
        rtol=float(solver["rtol"]),
        atol=float(solver["atol"]),
        max_step=float(solver["max_step"]),
    )
    obs_layer = apply_outflow_lag(
        sim,
        tau_lag_s,
        ambient_temp_C=ambient_temp_C,
        vessel_equivalent_ml=vessel_eq,
        lambda_server_ambient=float(getattr(params_try, "lambda_server_ambient", 0.0)),
    )
    t_sim = np.asarray(sim["t"], dtype=float)
    v_pred_obs = np.interp(t_obs, t_sim, np.asarray(obs_layer["v_cup_ml"], dtype=float))
    q_pred_mlps = np.diff(v_pred_obs) / np.maximum(dt_obs, 1e-12)
    if case.get("stop_operator") == "level":
        stop_model_s = model_level_stop_time(
            obs_layer, t_sim, case["t_obs_full"], case["stop_level_valid_full"],
            case["protocol"].last_pour_end())
    else:
        stop_model_s = observed_stop_time_from_layer(obs_layer, t_sim, case["protocol"])

    terms: dict[str, float] = {}

    # ── 1. 累積出液 ────────────────────────────────────────────────────────
    # σ 逐點（F9 規則 4：讀取時刻誤差傳播）；舊 case bundle 沒有此鍵時退回常數 σ_V。
    sigma_v = np.asarray(
        case.get("sigma_v_obs_ml", np.full(t_obs.size, MEASUREMENT_SIGMA["v_out_ml"])),
        dtype=float,
    )[fit_mask]
    v_resid = v_pred_obs[fit_mask] - v_out_obs[fit_mask]
    terms["volume"] = float(np.sum((v_resid / sigma_v) ** 2))
    # 每一項的帶號殘差（Σ r² ≡ 該項）；組成 `residuals` 給 least_squares 型的 stage 使用
    signed: dict[str, np.ndarray] = {"volume": v_resid / sigma_v}
    n_obs = int(v_resid.size)

    # ── 2. 目視停流時刻 ────────────────────────────────────────────────────
    stop_err = float(stop_model_s - case["stop_flow_time_s"])
    terms["stop_time"] = float((stop_err / MEASUREMENT_SIGMA["stop_time_s"]) ** 2)
    signed["stop_time"] = np.array([stop_err / MEASUREMENT_SIGMA["stop_time_s"]])
    n_obs += 1

    # ── 3. 杯溫：同一次沖煮有分享壺溫時序時用時序（F11），否則用單點 ─────
    # Why 二擇一（F11，同 F6b 處理 retention 的原則）：影片 case 的單點杯溫
    #     `final_coffee_temp_C` 就是末 3 個上行無旗標格的中位數——時序末段已包含同一個
    #     觀測。兩者同時進 χ² 等於把同一個讀值計兩次、n_obs 虛增。時序項存在時單點項
    #     不計分、不計入 n_obs，但 `cup_temp_error_C` 照算（診斷與 benchmark gate 用）。
    server_series_t = np.asarray(case.get("server_series_t", np.zeros(0)), dtype=float)
    outflow_series_t = np.asarray(case.get("outflow_series_t", np.zeros(0)), dtype=float)
    has_server_series = server_series_t.size > 0
    final_cup_temp_C = case["final_cup_temp_C"]
    mixed_temp = None
    temp_err = None
    terms["cup_temp"] = 0.0
    if final_cup_temp_C is not None:
        mixed_temp = mixed_cup_temperature_C(
            {
                **sim,
                "q_out_mlps": obs_layer["q_cup_mlps"],
                "T_C": obs_layer["T_cup_C"],
                "T_server_C": obs_layer["T_server_C"],
            },
            ambient_temp_C=ambient_temp_C,
            vessel_equivalent_ml=vessel_eq,
            t_read_s=case["final_temp_read_time_s"],
        )
        temp_err = float(mixed_temp - final_cup_temp_C)
        if not has_server_series:
            terms["cup_temp"] = float((temp_err / MEASUREMENT_SIGMA["cup_temp_C"]) ** 2)
            signed["cup_temp"] = np.array([temp_err / MEASUREMENT_SIGMA["cup_temp_C"]])
            n_obs += 1

    # ── 3b. 分享壺溫 / 出水口溫時序（F11；遮罩見 `_thermal_series_masks`）──────
    # χ²_Ts = Σ_i ((T_server_model(t_i) − T_server_obs(t_i)) / σ_Ts)²，σ_Ts = 1.0 °C；
    # 出水口同式（σ = 1.5 °C），僅在 `OUTFLOW_TEMP_SERIES_IN_CHI2` 時存在。
    server_series_resid = np.zeros(0)
    outflow_series_resid = np.zeros(0)
    if has_server_series:
        ts_model = np.interp(server_series_t, t_sim, np.asarray(obs_layer["T_server_C"], dtype=float))
        server_series_resid = ts_model - np.asarray(case["server_series_obs_C"], dtype=float)
        terms["server_temp_series"] = float(np.sum(
            (server_series_resid / MEASUREMENT_SIGMA["server_temp_series_C"]) ** 2))
        signed["server_temp_series"] = server_series_resid / MEASUREMENT_SIGMA["server_temp_series_C"]
        n_obs += int(server_series_resid.size)
    if outflow_series_t.size > 0:
        to_model = np.interp(outflow_series_t, t_sim, np.asarray(obs_layer["T_cup_C"], dtype=float))
        outflow_series_resid = to_model - np.asarray(case["outflow_series_obs_C"], dtype=float)
        terms["outflow_temp_series"] = float(np.sum(
            (outflow_series_resid / MEASUREMENT_SIGMA["outflow_temp_series_C"]) ** 2))
        signed["outflow_temp_series"] = outflow_series_resid / MEASUREMENT_SIGMA["outflow_temp_series_C"]
        n_obs += int(outflow_series_resid.size)

    # ── 4. 溶出質量（TDS × 量測 V_out）────────────────────────────────────
    final_tds_gl_obs = case["final_tds_gl"]
    t_read_tds = case["t_final_obs_s"]
    v_out_obs_L = max(case["v_out_final_obs_ml"] * 1e-3, 1e-9)
    m_ext_pred = (
        float(np.interp(t_read_tds, t_sim, np.asarray(sim["M_extracted_g"], dtype=float)))
        if "M_extracted_g" in sim
        else None
    )
    tds_pred_measured_denom = None if m_ext_pred is None else float(m_ext_pred / v_out_obs_L)
    tds_err = None
    terms["extracted_mass"] = 0.0
    if final_tds_gl_obs is not None and m_ext_pred is not None:
        m_ext_obs = float(final_tds_gl_obs) * v_out_obs_L
        sigma_m_ext = MEASUREMENT_SIGMA["tds_gl"] * v_out_obs_L
        terms["extracted_mass"] = float(((m_ext_pred - m_ext_obs) / sigma_m_ext) ** 2)
        signed["extracted_mass"] = np.array([(m_ext_pred - m_ext_obs) / sigma_m_ext])
        tds_err = float(tds_pred_measured_denom - float(final_tds_gl_obs))
        n_obs += 1

    # ── 5. 保水時序：**診斷專用，不進 χ²、不計入 n_obs**（F6b）────────────
    # 模型保水 = 床內保水 + 濾杯出口暫存 + 濾紙/杯壁潤濕（Class B 常數 × 潤濕狀態 w）
    # w_wet 缺席（舊版 core）時該項為 0，不憑空加一個沒有依據的常數。
    #
    # Why 不進 loss：量測端的 `retained_mass_g` 逐列等於 `poured − drained`
    # （四 case 實測 max |差| = 2e-14），因此保水殘差是 V_out 殘差的線性重排。
    # 計進 χ² 等於把同一條殘差罰兩次（有效 σ_V 砍成 3.0/√2），並且讓 n_obs
    # 虛增一倍、dof 跟著錯。完整論證見 `MEASUREMENT_SIGMA` 的 Why。
    ret_pred_sim = np.asarray(sim.get("retained_ml", np.zeros_like(t_sim)), dtype=float)
    w_wet = np.clip(np.asarray(sim.get("w_wet", np.zeros_like(t_sim)), dtype=float), 0.0, 1.0)
    paper_holdup = MEASURED_PAPER_HOLDUP_ML * w_wet
    ret_pred_full = (
        ret_pred_sim
        + np.asarray(obs_layer["v_hold_ml"], dtype=float)
        + paper_holdup
    )
    ret_pred_obs = np.interp(t_obs, t_sim, ret_pred_full)
    ret_resid = ret_pred_obs[fit_mask] - case["retained_obs"][fit_mask]
    retention_rmse = float(np.sqrt(np.mean(ret_resid ** 2))) if ret_resid.size else float("nan")
    fit_idx = np.flatnonzero(fit_mask)
    last_fit_idx = int(fit_idx[-1]) if fit_idx.size else int(t_obs.size - 1)

    chi2_data = float(sum(terms.values()))

    # ── 6. prior 項（不計入 N_obs）─────────────────────────────────────────
    prior_terms: dict[str, float] = {}
    anchor = (
        float(k_beta_prior_psd)
        if k_beta_prior_psd is not None
        else float(getattr(params_try, "k_beta_prior_psd", params_try.k_beta))
    )
    sigma_dex = float(getattr(params_try, "k_beta_prior_sigma_dex", KBETA_PRIOR_SIGMA_DEX))
    prior_terms["k_beta_psd"] = float(
        ((np.log10(max(params_try.k_beta, 1e-30)) - np.log10(max(anchor, 1e-30))) / sigma_dex) ** 2
    )
    signed["prior:k_beta_psd"] = np.array(
        [(np.log10(max(params_try.k_beta, 1e-30)) - np.log10(max(anchor, 1e-30))) / sigma_dex])
    u_liq = getattr(params_try, "U_liquid_dripper_W_m2K", None)
    prior_terms["U_liquid_dripper"] = 0.0
    if u_liq is not None and float(u_liq) > 0.0:
        prior_terms["U_liquid_dripper"] = float(
            ((np.log10(float(u_liq)) - np.log10(U_LIQUID_DRIPPER_PRIOR_W_M2K))
             / U_LIQUID_DRIPPER_PRIOR_SIGMA_DEX) ** 2
        )
        signed["prior:U_liquid_dripper"] = np.array(
            [(np.log10(float(u_liq)) - np.log10(U_LIQUID_DRIPPER_PRIOR_W_M2K)) / U_LIQUID_DRIPPER_PRIOR_SIGMA_DEX])
    # `tau_lag` 的 prior 項已於 F6b 移除：它自 F6b 起是凍結的 Class B 幾何常數
    # （`TAU_LAG_FIXED_S`），不是自由參數。對凍結值加 prior 只會在每一次
    # evaluate 上加同一個常數（中心 1.0 s vs 凍結值 0.5 s → +1.01），既不是
    # 資料也不是約束，只會污染回報的 χ²。
    # `k_beta` 的 prior 項**保留**：它凍結在 prior 中心上，該項恆等於 0，
    # 因此不影響任何最佳化；留著它的唯一作用是 reload 路徑的 tripwire——
    # 若有人載入舊 summary 的 `k_beta_fit`，偏離會立刻在 χ² 上顯形。
    n_corey = getattr(params_try, "sat_rel_perm_exp", None)
    if n_corey is not None and float(n_corey) > 0.0:
        prior_terms["sat_rel_perm_exp"] = float(
            ((np.log10(float(n_corey)) - np.log10(SAT_REL_PERM_EXP_PRIOR))
             / SAT_REL_PERM_EXP_PRIOR_SIGMA_DEX) ** 2
        )
        signed["prior:sat_rel_perm_exp"] = np.array(
            [(np.log10(float(n_corey)) - np.log10(SAT_REL_PERM_EXP_PRIOR)) / SAT_REL_PERM_EXP_PRIOR_SIGMA_DEX])
    for _name, (_center, _sigma_dex) in EXTRACTION_FIT_PRIORS.items():
        _val = getattr(params_try, _name, None)
        if _val is not None and float(_val) > 0.0:
            prior_terms[f"ext:{_name}"] = float(
                ((np.log10(float(_val)) - np.log10(_center)) / _sigma_dex) ** 2
            )
            signed[f"prior:ext:{_name}"] = np.array([(np.log10(float(_val)) - np.log10(_center)) / _sigma_dex])
    chi2 = chi2_data + float(sum(prior_terms.values()))
    # 水力子目標（stage 1/2/4 的最佳化對象）。
    # What：只含水力觀測（V_out 時序、停流）與水力參數的 prior。
    # Why：熱端與萃取參數在 stage 5/7 才擬合；stage 1/2 時杯溫與分享壺溫殘差
    #      主要反映尚未擬合的 λ_server / U（F12c 實測 kinu27 stage 1 的熱項 ≈ 65），
    #      若讓水力參數最小化總 χ²，optimizer 會扭曲水力去補熱端誤差——正是
    #      CLAUDE.md §3.3 / §6 禁止的「用水力吸收熱誤差」。水力 ↔ 熱的真實耦合
    #      （μ(T) 進 Darcy）仍由 stage 5 以總 χ² 評估時納入。
    chi2_hydraulic = float(
        terms["volume"] + terms["stop_time"]
        + prior_terms["k_beta_psd"] + prior_terms.get("sat_rel_perm_exp", 0.0)
    )

    # ── 7. 合法性 gate：溫度 clip 代表解已不是原方程的解 ─────────────────
    clip_fraction = float(sim.get("clip_active_fraction", 0.0))
    clip_flag = bool(clip_fraction > CLIP_ACTIVE_FRACTION_MAX)
    if clip_flag:
        chi2 += CLIP_PENALTY_CHI2
        chi2_hydraulic += CLIP_PENALTY_CHI2

    # 帶號殘差向量：Σ r² ≡ chi2 / chi2_hydraulic（least_squares 型 stage 的輸入）。
    # Why：χ² 本身是加權殘差平方和，給 optimizer 殘差向量才能用 Gauss-Newton 型的
    #      Jacobian 步；只給純量時 Powell 一次水力 stage 要 ~1200 次模擬（EXP-20261005-HYD-LSQ）。
    clip_resid = [np.array([np.sqrt(CLIP_PENALTY_CHI2)])] if clip_flag else []
    hyd_resid = np.concatenate([signed[k] for k in
                                ("volume", "stop_time", "prior:k_beta_psd", "prior:sat_rel_perm_exp")
                                if k in signed] + clip_resid)
    all_resid = np.concatenate(list(signed.values()) + clip_resid)
    # 兩條路徑必須是同一個量；不一致代表有人改了 χ² 的組成卻沒同步這裡
    for _vec, _target, _label in ((hyd_resid, chi2_hydraulic, "chi2_hydraulic"), (all_resid, chi2, "chi2")):
        if not np.isclose(float(_vec @ _vec), _target, rtol=1e-12, atol=1e-12):
            raise RuntimeError(f"殘差向量 Σr² = {float(_vec @ _vec)!r} ≠ {_label} = {_target!r}")

    dof = max(n_obs - int(n_fit_params), 1)
    # 白噪音檢定吃標準化殘差（F12a；見 WHITENESS_SUBSET_SIGMA_MAX_ML 的 Why）。
    z_resid = v_resid / sigma_v
    diag = residual_diagnostics(z_resid)
    low_sigma = sigma_v <= float(WHITENESS_SUBSET_SIGMA_MAX_ML)
    diag_low = residual_diagnostics(z_resid[low_sigma])
    diag_raw = residual_diagnostics(v_resid)
    water_resid = np.asarray(sim.get("water_balance_residual_ml", [0.0]), dtype=float)

    out = {
        "chi2": float(chi2),
        "chi2_hydraulic": float(chi2_hydraulic),
        "hydraulic_residuals": hyd_resid,
        "residuals": all_resid,
        "chi2_data": float(chi2_data),
        "reduced_chi2": float(chi2_data / dof),
        "dof": int(dof),
        "n_obs": int(n_obs),
        "n_fit_params": int(n_fit_params),
        "chi2_terms": terms,
        "chi2_prior_terms": prior_terms,
        "total_loss": float(chi2),          # 向後相容 alias；語意見 docstring
        # 殘差與結構檢定
        "v_residual_ml": v_resid,
        "retention_residual_ml": ret_resid,
        "residual_lag1": diag["lag1"],
        "durbin_watson": diag["durbin_watson"],
        "runs_z": diag["runs_z"],
        "residual_diagnostics_basis": "standardized r/sigma",
        # 附報（不 gate）：只取 σ-class ≤ 6 mL 的子序列；以及舊定義（mL 殘差）供前後對照
        "residual_lag1_lowsigma": diag_low["lag1"],
        "durbin_watson_lowsigma": diag_low["durbin_watson"],
        "n_resid_lowsigma": int(low_sigma.sum()),
        "residual_lag1_unweighted": diag_raw["lag1"],
        "durbin_watson_unweighted": diag_raw["durbin_watson"],
        # 診斷指標（不進 loss）
        "volume_rmse": float(np.sqrt(np.mean(v_resid ** 2))) if v_resid.size else float("nan"),
        "velocity_rmse": float(np.sqrt(np.mean(
            (q_pred_mlps[case["obs_interval_mask"]] - case["q_obs_mlps"][case["obs_interval_mask"]]) ** 2
        ))) if np.any(case["obs_interval_mask"]) else float("nan"),
        "retention_rmse_ml": retention_rmse,
        # 末段保水取**最後一個進 fit 的觀測列**，不是 CSV 的最後一列。
        # Why（F6b）：`use_for_fit=0` 的列是被標註為不可信的量測（例如
        # kinu29 4:12 t=130 的 retained = −7.2 g，drained > poured，違反質量守恆）。
        # 既然它不進殘差，就沒有理由讓它獨自定義「末段保水」這個診斷與 gate 的分母。
        "retention_final_model_ml": float(ret_pred_obs[last_fit_idx]),
        "retention_final_obs_ml": float(case["retained_obs"][last_fit_idx]),
        "retention_final_time_s": float(t_obs[last_fit_idx]),
        "paper_holdup_final_ml": float(paper_holdup[-1]),
        # 觀測層與量測對應
        "stop_model_s": float(stop_model_s),
        "cup_stop_time_s": float(stop_model_s),
        "stop_flow_time_s": case["stop_flow_time_s"],
        "stop_operator": case.get("stop_operator", "q_threshold"),
        "cup_stop_time_error_s": stop_err,
        "drain_time_error_s": stop_err,      # deprecated 別名（expand 期保留一個週期）
        "mixed_cup_temp_C": mixed_temp,
        "final_cup_temp_C": final_cup_temp_C,
        "cup_temp_error_C": temp_err,
        # F11 熱時序項（進 χ² 的點；空 = 該項不存在）
        "server_series_residual_C": server_series_resid,
        "outflow_series_residual_C": outflow_series_resid,
        "server_series_n": int(server_series_resid.size),
        "outflow_series_n": int(outflow_series_resid.size),
        "server_series_rmse_C": (float(np.sqrt(np.mean(server_series_resid ** 2)))
                                 if server_series_resid.size else None),
        "server_series_bias_C": (float(np.mean(server_series_resid))
                                 if server_series_resid.size else None),
        "outflow_series_rmse_C": (float(np.sqrt(np.mean(outflow_series_resid ** 2)))
                                  if outflow_series_resid.size else None),
        "outflow_series_bias_C": (float(np.mean(outflow_series_resid))
                                  if outflow_series_resid.size else None),
        "final_tds_gl_obs": final_tds_gl_obs,
        "m_extracted_pred_g": m_ext_pred,
        "tds_pred_measured_denominator": tds_pred_measured_denom,
        "final_tds_gl_pred": tds_pred_measured_denom,
        "tds_error_gl": tds_err,
        # 守恆與合法性
        "water_balance_residual_ml": float(np.max(np.abs(water_resid))),
        "energy_residual_fraction": float(sim.get("energy_residual_fraction", 0.0)),
        "clip_active_fraction": clip_fraction,
        "clip_flag": clip_flag,
        # 預測序列
        "v_pred_obs_ml": v_pred_obs,
        "q_pred_obs_mlps": q_pred_mlps,
        "retention_pred_obs_ml": ret_pred_obs,
        "tau_lag_s": float(tau_lag_s),
        "k_beta_prior_psd": float(anchor),
        "data_quality_flags": list(case.get("data_quality_flags", [])),
    }
    if keep_sim:
        out["sim"] = sim
        out["obs_layer"] = obs_layer
    return out


def _channel_unflagged(flags: list[str] | None, channel: str, n: int) -> np.ndarray:
    """
    LCD 讀值旗標 → 該通道（"U" 上行 = 分享壺、"L" 下行 = 出水口）是否可用。

    Why: V1 盲測顯示溫度讀錯集中在有鬼影旗標的格（~6% 格 ≥ 1 °C 誤差），診斷 RMSE
         只取該通道無旗標的格；`no_frame`（1 s 格點附近 0.6 s 內無影格）兩通道皆不用。
    """
    if flags is None:
        return np.ones(n, dtype=bool)
    out = np.ones(n, dtype=bool)
    for i, f in enumerate(flags):
        segs = [x.strip() for x in str(f).split(";") if x.strip()]
        out[i] = not any(x == "no_frame" or x.startswith(channel) for x in segs)
    return out


def full_series_diagnostics(case: dict, sim: dict, obs_layer: dict) -> dict:
    """
    把模型插到完整觀測格點上（影片版 1 s），並做同一次沖煮的熱時序診斷（F10）。

    What:
        - `v_pred_obs_full_ml` / `retention_pred_obs_full_ml`：完整格點上的模型出液 / 保水。
        - 影片版另回傳熱診斷（**不進 χ²**）：
            server：模型 `T_server_C` vs LCD 上行 `server_temp_C`，取液面可見（壺內有液）
                    且上行無旗標的格；
            outflow：模型出口釋放溫度 `T_cup_C` vs LCD 下行 `outflow_temp_C`，另限
                    t ≤ 目視停流（停流後探頭在空氣中，讀的不是出流）。
          RMSE、平均偏差（模型 − 量測）與點數。
    Why:
        AUD-2 要求同一次沖煮的熱時序；先當診斷揭露，是否進 loss 留給下一輪
        （進 loss 需先處理探頭位置 / 液位覆蓋與 LCD 鬼影的誤差模型）。
    """
    t_sim = np.asarray(sim["t"], dtype=float)
    t_full = np.asarray(case.get("t_obs_full", case["t_obs"]), dtype=float)
    out = {
        "t_obs_full_s": t_full,
        "v_out_obs_full_ml": np.asarray(case.get("v_out_obs_full", case["v_out_obs"]), dtype=float),
        "v_in_obs_full_ml": np.asarray(case.get("v_in_obs_full", case["v_in_obs"]), dtype=float),
        "retained_obs_full_ml": np.asarray(case.get("retained_obs_full", case["retained_obs"]), dtype=float),
        "fit_mask_full": np.asarray(case.get("fit_mask_full", case["fit_mask"]), dtype=bool),
        "sigma_v_obs_full_ml": np.asarray(case.get("sigma_v_obs_full_ml", case["sigma_v_obs_ml"]), dtype=float),
        "v_pred_obs_full_ml": np.interp(t_full, t_sim, np.asarray(obs_layer["v_cup_ml"], dtype=float)),
    }
    ret_model = (np.asarray(sim.get("retained_ml", np.zeros_like(t_sim)), dtype=float)
                 + np.asarray(obs_layer["v_hold_ml"], dtype=float)
                 + MEASURED_PAPER_HOLDUP_ML * np.clip(
                     np.asarray(sim.get("w_wet", np.zeros_like(t_sim)), dtype=float), 0.0, 1.0))
    out["retention_pred_obs_full_ml"] = np.interp(t_full, t_sim, ret_model)

    # F11：熱時序進 χ² 的遮罩與觀測窗設定（作圖標示納入 / 排除、summary 稽核）。
    zeros = np.zeros(t_full.size, dtype=bool)
    out.update({
        "server_series_mask_full": np.asarray(case.get("server_series_mask_full", zeros), dtype=bool),
        "outflow_series_mask_full": np.asarray(case.get("outflow_series_mask_full", zeros), dtype=bool),
        "outflow_series_candidate_mask_full": np.asarray(
            case.get("outflow_series_candidate_mask_full", zeros), dtype=bool),
        "v_immersion_ml": case.get("v_immersion_ml"),
        "server_series_qc": case.get("server_series_qc", "no_series"),
        "server_energy_closure_c_eff_ml": case.get("server_energy_closure_c_eff_ml"),
        "server_series_min_v_ml": float(SERVER_SERIES_MIN_V_ML),
        "outflow_temp_series_in_chi2": bool(OUTFLOW_TEMP_SERIES_IN_CHI2),
        "measurement_sigma": dict(MEASUREMENT_SIGMA),   # viz 畫 ±σ 用（viz 不得 import fitting）
        "server_series_excluded": ";".join(
            f"{k}={v}" for k, v in (case.get("server_series_excluded") or {}).items()),
        "outflow_series_excluded": ";".join(
            f"{k}={v}" for k, v in (case.get("outflow_series_excluded") or {}).items()),
    })
    server_obs = case.get("server_temp_obs_C")
    outflow_obs = case.get("outflow_temp_obs_C")
    if server_obs is None or outflow_obs is None:
        return out
    n = t_full.size
    flags = case.get("temp_flag")
    # 壺內液位可讀即可（F12a：濾杯移開後的列不進 V_out χ²，但壺溫讀值仍有效）。
    liquid = np.asarray(case.get("level_visible_full", out["fit_mask_full"]), dtype=bool)
    srv_model = np.interp(t_full, t_sim, np.asarray(obs_layer["T_server_C"], dtype=float))
    out_model = np.interp(t_full, t_sim, np.asarray(obs_layer["T_cup_C"], dtype=float))
    m_srv = liquid & np.isfinite(server_obs) & _channel_unflagged(flags, "U", n)
    m_out = (liquid & (t_full <= float(case.get("outflow_obs_end_s", case["stop_flow_time_s"])))
             & np.isfinite(outflow_obs) & _channel_unflagged(flags, "L", n))

    def _stats(model, obs, m):
        d = model[m] - obs[m]
        if d.size == 0:
            return float("nan"), float("nan"), 0
        return float(np.sqrt(np.mean(d ** 2))), float(np.mean(d)), int(d.size)

    out.update({
        "server_temp_obs_C": server_obs,
        "outflow_temp_obs_C": outflow_obs,
        "server_temp_model_C": srv_model,
        "outflow_temp_model_C": out_model,
        "thermal_server_mask": m_srv,
        "thermal_outflow_mask": m_out,
    })
    (out["thermal_video_server_rmse_C"], out["thermal_video_server_bias_C"],
     out["thermal_video_server_n"]) = _stats(srv_model, server_obs, m_srv)
    (out["thermal_video_outflow_rmse_C"], out["thermal_video_outflow_bias_C"],
     out["thermal_video_outflow_n"]) = _stats(out_model, outflow_obs, m_out)
    # F11 樣本外檢查：出水口溫只在「連續出流」窗（`_thermal_series_masks` 的候選點：
    # q_obs ≥ 0.5 mL/s、t ≥ 10 s、無旗標、stride 格點）上才代表流出液溫；它不進 χ²
    # （OUTFLOW_TEMP_SERIES_IN_CHI2 = False），因此是對 server 時序擬出之 U 的獨立檢驗。
    m_gate = np.asarray(case.get("outflow_series_candidate_mask_full", zeros), dtype=bool)
    (out["thermal_video_outflow_gated_rmse_C"], out["thermal_video_outflow_gated_bias_C"],
     out["thermal_video_outflow_gated_n"]) = _stats(out_model, outflow_obs, m_gate)
    # F12a：出水口熱電偶斷流時刻與該時刻的模型杯中流率（診斷，不進 χ²；見 THERMO_BREAK_* 的 Why）。
    t_break = thermo_break_time_s(t_full, outflow_obs, case["protocol"].last_pour_end())
    t_rm = case.get("dripper_removed_time_s")
    out["thermo_break_s"] = t_break
    out["model_q_at_thermo_break_mlps"] = (
        float(np.interp(t_break, t_sim, np.asarray(obs_layer["q_cup_mlps"], dtype=float)))
        if t_break is not None else None)
    out["dripper_removed_time_s"] = t_rm
    out["thermo_break_minus_dripper_removed_s"] = (
        float(t_break - float(t_rm)) if (t_break is not None and t_rm is not None) else None)
    return out


def thermo_break_time_s(t_full: np.ndarray, outflow_obs: np.ndarray, t_last_pour_end: float) -> float | None:
    """
    出水口熱電偶讀值的斷流時刻（F12a 診斷；規則見 `THERMO_BREAK_WINDOW_S` 的 What）。

    不看 LCD 旗標：V1 在這一段的旗標本身就是在描述這個下降（「L falling」），不是讀錯。
    找不到 ≥ 5 °C 的下降 → None。
    """
    t = np.asarray(t_full, dtype=float)
    to = np.asarray(outflow_obs, dtype=float)
    for i in np.flatnonzero(t > float(t_last_pour_end)):
        prev = (t >= t[i] - float(THERMO_BREAK_WINDOW_S)) & (t < t[i]) & np.isfinite(to)
        if not np.isfinite(to[i]) or prev.sum() < 2:
            continue
        ref = float(np.median(to[prev]))
        if to[i] <= ref - float(THERMO_BREAK_DROP_C):
            j = i - 1
            while j > 0 and not (np.isfinite(to[j]) and to[j] >= ref - 1.0):
                j -= 1
            return float(0.5 * (t[j] + t[j + 1]))
    return None


def evaluate_measured_flow_fit(
    csv_path: str | Path,
    params_try: V60Params,
    tau_lag_s: float,
    weights: dict | None = None,
    vessel_equivalent_ml: float | None = MEASURED_VESSEL_EQUIV_ML,
    n_eval: int | None = None,
    rtol: float | None = None,
    atol: float | None = None,
    max_step: float | None = None,
    *,
    solver: dict | None = None,
    k_beta_prior_psd: float | None = None,
    n_fit_params: int = DEFAULT_LIVE_PARAM_COUNT,
) -> dict:
    """
    用 measured flow case 評估單一參數組的 χ² 與診斷指標。

    What:
        載入 case → `evaluate_case` → 補上 benchmark / identifiability / 繪圖
        需要的觀測序列。**與 fit 主流程共用同一個 χ²**，不再有第二份實作。

    Why:
        benchmark、identifiability 與正式 fitting 必須共享同一套評分定義，
        否則每個工具都在優化不同目標，結果不可比較。舊版兩處各寫一遍
        （`evaluate_measured_flow_fit` 與 `_evaluate_loss`），兩份的
        prior anchor 在 fit 與 reload 時甚至取到不同的值（AUD-6）。

    `weights` 參數已**停用**（保留簽名以免破壞既有呼叫端）：χ² 的權重由
    `MEASUREMENT_SIGMA` 決定，不再可調。傳入非 None 會發 DeprecationWarning。
    `n_eval / rtol / atol / max_step` 為 legacy 覆寫入口；預設走 `SOLVER_FINE`。
    """
    if weights is not None:
        warnings.warn(
            "evaluate_measured_flow_fit(weights=...) 已停用：loss 改為 σ 正規化 χ²，"
            "權重由 MEASUREMENT_SIGMA 決定。",
            DeprecationWarning,
            stacklevel=2,
        )
    solver_cfg = dict(SOLVER_FINE if solver is None else solver)
    for key, val in (("n_eval", n_eval), ("rtol", rtol), ("atol", atol), ("max_step", max_step)):
        if val is not None:
            solver_cfg[key] = val

    case = prepare_measured_case(csv_path)
    out = evaluate_case(
        case,
        params_try,
        tau_lag_s,
        vessel_equivalent_ml=vessel_equivalent_ml,
        solver=solver_cfg,
        k_beta_prior_psd=k_beta_prior_psd,
        n_fit_params=n_fit_params,
    )
    full = full_series_diagnostics(case, out["sim"], out["obs_layer"])
    out.update(full)
    out["full_series"] = full
    out["provenance"] = _case_provenance(case)
    out.update({
        "csv_path": str(csv_path),
        "meta": case["meta"],
        "protocol": case["protocol"],
        "t_obs_s": case["t_obs"],
        "v_in_obs_ml": case["v_in_obs"],
        "v_out_obs_ml": case["v_out_obs"],
        "v_out_final_obs_ml": case["v_out_final_obs_ml"],
        "retained_obs_ml": case["retained_obs"],
        "q_obs_mlps": case["q_obs_mlps"],
        "fit_mask": case["fit_mask"],
        "sigma_v_obs_ml": case["sigma_v_obs_ml"],
        "preprocess_corrections": case["preprocess_corrections"],
        "max_pour_rate_g_s": case["max_pour_rate_g_s"],
        "solver": solver_cfg,
        **_case_provenance(case),
    })
    return out


def _case_provenance(case: dict) -> dict:
    """case 的量測來源與時間基準（F10），summary / benchmark / 報告共用同一組鍵。"""
    return {
        "profile_source": case.get("profile_source", "log"),
        "profile_path": case.get("profile_path", case.get("csv_path", "")),
        "video_id": case.get("video_id", ""),
        "time_base": case.get("time_base", "scale_timer_s"),
        "scale_timer_rate_applied": case.get("scale_timer_rate_applied"),
        "reading_time_sigma_s": case.get("reading_time_sigma_s"),
        "fit_stride_s": case.get("fit_stride_s"),
        "final_coffee_temp_source": case.get("final_coffee_temp_source", "log_meta"),
    }


def thermal_series_summary(res: dict) -> dict:
    """
    χ² 評估結果中熱時序項的純量摘要（F11），fit summary / benchmark reload 共用同一組鍵。

    What: 各 χ² 分項（`chi2_term_<name>`）、進 χ² 的熱時序點數與模型 − 量測的 RMSE / 平均偏差。
    Why:  CLAUDE.md §6 要求回報 χ² 分解；熱時序進 loss 後，讀 summary 的人必須看得到
          它佔多少、用了幾個點，否則 reduced χ² 的變化無從歸因。
    """
    terms = res.get("chi2_terms", {}) or {}
    out = {f"chi2_term_{k}": float(terms.get(k, 0.0))
           for k in ("volume", "stop_time", "cup_temp", "extracted_mass",
                     "server_temp_series", "outflow_temp_series")}
    for key in ("server_series_n", "outflow_series_n", "server_series_rmse_C", "server_series_bias_C",
                "outflow_series_rmse_C", "outflow_series_bias_C"):
        out[key] = res.get(key)
    return out
