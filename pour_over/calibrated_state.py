"""校準狀態的定位與還原。

What: 從 measured case 與 summary 還原模型參數、凍結 prior 及實際 live 集合。
Why: 展示與評估共用欄位規則，新增 closure 時不必同步維護兩套還原實作。
"""

import csv
import dataclasses
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .measured_io import _measured_setup_overrides, load_flow_profile_csv
from .params import RoastProfile, V60Params


DEFAULT_MEASURED_FLOW_CSV = "data/kinu_29_light/4:12/kinu29_light_20g_flow_profile.csv"
DEFAULT_MEASURED_FLOW_FIT_PLOT = "data/kinu_29_light/4:12/kinu29_light_20g_flow_fit.png"
DEFAULT_MEASURED_FLOW_FIT_SUMMARY = "data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_summary.csv"
CANONICAL_FLOW_CSV_NAME = Path(DEFAULT_MEASURED_FLOW_CSV).name


def data_dir() -> Path:
    """資料目錄以套件位置定位，展示不依賴目前工作目錄。"""
    return Path(__file__).resolve().parents[1] / "data"


def canonical_case_dir() -> Path:
    """展示與 fitting 的 canonical case 共用同一個路徑來源。"""
    return data_dir().parent / Path(DEFAULT_MEASURED_FLOW_CSV).parent


def summary_path_for(csv_path: str | Path) -> Path:
    """同目錄短 stem 優先，保留舊 summary 命名的讀取相容性。"""
    case_dir = Path(csv_path).resolve().parent
    stem = Path(csv_path).name.replace("_flow_profile.csv", "")
    preferred = case_dir / f"{stem}_flow_fit_summary.csv"
    if preferred.exists():
        return preferred
    hits = sorted(case_dir.glob("*_flow_fit_summary.csv")) or \
        sorted(case_dir.glob("*_flow_fit_*_summary.csv"))
    return hits[0] if hits else preferred


def summary_float(summary: dict, key: str, default=None):
    """缺欄、空字串或非數字沿用既有 summary fallback。"""
    raw = summary.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class CalibratedState:
    """還原後的模型與評估所需記帳，保持與同一份 summary 綁定。"""

    params: V60Params
    profile: dict | None
    summary: dict
    tau_lag_s: float | None
    k_beta_prior_psd: float | None
    fit_live_param_names: str

    @property
    def n_fit_params(self) -> int | None:
        """舊 summary 無 live 集合時交由評估沿用原本預設值。"""
        names = [name for name in self.fit_live_param_names.split(";") if name]
        return len(names) if names else None


def load_calibrated_state(
    csv_path: str | Path,
    summary_path: str | Path,
    *,
    for_showcase: bool = False,
    verbose: bool = False,
) -> CalibratedState:
    """還原 calibrated state；展示保留缺檔回退，正式評估要求完整輸入。

    What: measured setup、roast prior 與 summary closure 的組合只在此處實作。
    Why: 展示允許缺量測時使用標準 recipe，評估則不得靜默評估未校準狀態；
         這兩個既有情境的缺檔與 legacy 政策必須明示，而不能各寫一套 loader。
    """
    flow_path = Path(csv_path)
    summary_csv = Path(summary_path)
    bins_csv = flow_path.parent / "kinu29_psd_bins.csv"
    if for_showcase:
        if not bins_csv.exists():
            bins_csv = data_dir() / "kinu29_psd_bins.csv"
        if not bins_csv.exists():
            return CalibratedState(V60Params(), None, {}, None, None, "")
    elif not summary_csv.exists():
        raise FileNotFoundError(
            "evaluation mode 不允許自動 refit；找不到 calibrated summary："
            f" {summary_csv}。請先執行 calibration / benchmark。"
        )

    summary = {}
    if summary_csv.exists():
        with summary_csv.open("r", encoding="utf-8", newline="") as stream:
            summary = next(csv.DictReader(stream))
    prof = load_flow_profile_csv(flow_path) if flow_path.exists() or not for_showcase else None
    meta = prof["meta"] if prof is not None else None
    roast_map = {"light": RoastProfile.LIGHT, "medium": RoastProfile.MEDIUM, "dark": RoastProfile.DARK}
    base = V60Params()
    measured = {"psd_bins_csv_path": str(bins_csv)} if for_showcase else {}
    if meta is not None:
        roast_key = str(meta.get("roast", "")).strip().lower() if for_showcase else meta["roast"].strip().lower()
        roast = roast_map.get(roast_key)
        if roast is None and not for_showcase:
            raise ValueError(f"未知烘焙度：{meta['roast']}")
        if roast is not None:
            base = V60Params.for_roast(roast)
        measured.update(_measured_setup_overrides(meta, flow_csv_path=flow_path))
        measured.update(dose_g=float(meta["dose_g"]), h_bed=float(meta["bed_height_cm"]) / 100.0,
                        T_brew=float(meta["brew_temp_C"]) + 273.15)
    else:
        measured.update(h_bed=0.053, T_amb=23.0 + 273.15)

    fit = {}
    valid_fields = {field.name for field in dataclasses.fields(base)}
    dropped = []

    def set_field(name: str, value: float | None, *, positive: bool = False) -> None:
        if value is None or (positive and not value > 0.0):
            return
        if name in valid_fields:
            fit[name] = float(value)
        else:
            dropped.append(name)

    for name, key, positive in (
        ("k", "k_fit", True), ("k_beta", "k_beta_fit", False),
        ("pref_flow_coeff", "pref_flow_coeff_fit", False),
        ("sat_rel_perm_exp", "sat_rel_perm_exp_fit", True),
    ):
        if not for_showcase and name in ("k", "k_beta"):
            value = float(summary[key])
        else:
            default = getattr(base, name) if not for_showcase else None
            value = summary_float(summary, key, default)
        set_field(name, value, positive=positive and for_showcase)
    for name in ("pref_flow_open_rate", "pref_flow_tau_decay"):
        default = getattr(base, name) if not for_showcase else None
        value = summary_float(summary, f"{name}_fit", summary_float(summary, f"{name}_fixed", default))
        set_field(name, value)
    set_field("tau_wet_s", summary_float(summary, "tau_wet_s_fit"), positive=True)

    server_lambda = summary_float(summary, "server_cooling_lambda_fit")
    if not for_showcase:
        server_lambda = summary_float(summary, "server_cooling_lambda_fit",
                                      summary_float(summary, "lambda_server_ambient",
                                                    measured.get("lambda_server_ambient", 0.0)))
    if server_lambda is not None:
        measured["lambda_server_ambient"] = server_lambda
    u_fit = summary_float(summary, "U_liquid_dripper_fit")
    if u_fit is not None and u_fit > 0.0 and (for_showcase or np.isfinite(u_fit)):
        measured["U_liquid_dripper_W_m2K"] = u_fit
    elif not for_showcase:
        legacy_lambda = summary_float(summary, "lambda_liquid_dripper_fit")
        if legacy_lambda is not None:
            measured["lambda_liquid_dripper"] = legacy_lambda

    # 舊 residual 不能重新引入已由 V_imm 攜帶的殘餘飽和，展示原本也不讀此欄。
    if not for_showcase:
        residual = summary_float(summary, "sat_rel_perm_residual_fit")
        if float(base.sat_rel_perm_residual) == 0.0 and residual not in (None, 0.0):
            if verbose:
                print(f"  [reload] 忽略舊 summary 的 sat_rel_perm_residual_fit={residual:.3g}"
                      "（F2b 後殘餘飽和由 V_imm 攜帶，預設 0）")
        elif residual is not None:
            set_field("sat_rel_perm_residual", residual)

    names = str(summary.get("extraction_fit_param_names", "") or "").strip()
    values = str(summary.get("extraction_fit_param_values", "") or "").strip()
    if names and values:
        for name, raw in zip(names.split(";"), values.split(";")):
            if for_showcase:
                name, raw = name.strip(), raw.strip()
                if not name or not raw or name not in valid_fields:
                    continue
                value = summary_float({"value": raw}, "value")
            else:
                value = float(raw) if name and raw else None
            set_field(name, value)
    elif not for_showcase:
        # 舊萃取欄位已非模型參數，仍經 valid_fields 檢查；max_EY 保持 roast prior。
        for key, name in (("k_ext_slow_coef_fit", "k_ext_slow_coef"),
                          ("k_ext_fast_coef_fit", "k_ext_fast_coef")):
            set_field(name, summary_float(summary, key), positive=True)
    if dropped and verbose:
        print("  [reload] summary 記錄的欄位已不存在於目前的 V60Params，已略過："
              f"{', '.join(sorted(set(dropped)))}")

    # 評估保留量測覆寫優先序；展示保留既有表驅動欄位最後套用的相容行為。
    overrides = {**measured, **fit} if for_showcase else {**fit, **measured}
    params = dataclasses.replace(base, **overrides)
    live_names = str(summary.get("fit_live_param_names", "") or "").strip()
    tau_lag = summary_float(summary, "tau_lag_s") if for_showcase else float(summary["tau_lag_s"])
    return CalibratedState(params, prof, summary, tau_lag,
                           summary_float(summary, "k_beta_prior_psd"), live_names)
