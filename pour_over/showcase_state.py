"""
showcase_state.py — 展示頁與 compare_* 的基準狀態載入

What:
    集中管理 showcase / compare 圖使用的 calibrated baseline、
    預設量測注水曲線，以及由 baseline 衍生出的 grind / correction scenario。

Why:
    這些邏輯屬於「展示狀態選擇」，不是視覺化本身。
    把它們從 viz.py 抽離後，畫圖函式就能回到純輸入 -> 純輸出。
"""

from dataclasses import replace
from pathlib import Path

from .calibrated_state import (
    CANONICAL_FLOW_CSV_NAME,
    DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
    canonical_case_dir,
    data_dir as data_dir,
    load_calibrated_state,
)
from .measured_io import load_flow_profile_csv
from .params import PourProtocol, V60Params
from .preprocess import preprocess_flow_profile


def latest_protocol(protocol: PourProtocol | None = None) -> PourProtocol:
    """
    回傳展示頁預設使用的注水協議。

    What:
        優先使用 measured `V_in(t)`；若缺檔則退回標準 V60 recipe。

    Why:
        compare 圖應優先圍繞目前正式 benchmark case，而不是默默退回舊預設。
    """
    if protocol is not None:
        return protocol
    # F10：改用 canonical case 的量測（影片版優先）；舊版讀頂層 legacy 副本
    # `data/kinu29_light_20g_flow_profile.csv`（= kinu29 4:11 紀錄表）。
    flow_csv = canonical_case_dir() / CANONICAL_FLOW_CSV_NAME
    if flow_csv.exists():
        # F9：與 fitting 同一份量測預處理（注水率上限重建），否則展示用的注水協議
        # 與校準當下的協議不同，calibrated 參數就不是這條注水曲線的解。
        obs = preprocess_flow_profile(load_flow_profile_csv(flow_csv))
        return PourProtocol.from_cumulative_profile(obs["pour_knots"])
    return PourProtocol.standard_v60()


def latest_calibrated_params() -> V60Params:
    """展示與評估共用 calibrated-state 還原，保留展示情境的缺檔回退。

    What: canonical case、measured setup 與 summary closure 由同一個 loader 組裝。
    Why: compare_* 不再維護另一份欄位白名單，模型新增 closure 時展示會同步還原。
    """
    case_dir = canonical_case_dir()
    return load_calibrated_state(
        case_dir / CANONICAL_FLOW_CSV_NAME,
        case_dir / Path(DEFAULT_MEASURED_FLOW_FIT_SUMMARY).name,
        for_showcase=True,
    ).params


def scaled_grind_params(scale: float) -> V60Params:
    """
    用同一份 measured PSD 做等比縮放，生成 coarse / medium / fine。

    What: 以顯式 `psd_diameter_scale` 平移整條 measured PSD，並讓 `k` 依
          Kozeny-Carman 的 d² 關係同步縮放（尺度錨點為 Sauter d32）。
    Why:  舊實作透過覆寫 `D10_measured_m` 間接驅動縮放，把 resolution-bounded
          的 number-based D10 當成研磨度旋鈕；現在縮放倍率是直接輸入，
          而 d32 由縮放後的 PSD 自然得出。
    """
    base = latest_calibrated_params()
    ratio = max(float(scale), 1e-9)
    trial = replace(
        base,
        psd_diameter_scale=float(base.psd_diameter_scale) * ratio,
        k=float(base.k) * ratio ** 2,
    )
    base_prior = max(float(base.k_beta_prior_from_psd()), 1e-9)
    trial_prior = max(float(trial.k_beta_prior_from_psd()), 1e-9)
    scaled_k_beta = float(base.k_beta) * trial_prior / base_prior
    return replace(trial, k_beta=scaled_k_beta)


def latest_grind_configs() -> dict[str, V60Params]:
    """以 calibrated baseline 為中心建立最新 grind 對比。"""
    return {
        "Coarse": scaled_grind_params(1.35),
        "Medium": scaled_grind_params(1.00),
        "Fine": scaled_grind_params(0.78),
    }


def latest_correction_configs() -> dict[str, V60Params]:
    """用最新模型拆出 correction scenario，而不是回到舊 closure。"""
    base = latest_calibrated_params()
    no_clog = replace(base, k_beta=0.0, throat_relief_gain=0.0)
    clog_only = replace(base, throat_relief_gain=0.0)
    no_bypass = replace(base, psi=0.0, psi_beta=0.0)
    return {
        "No clogging": no_clog,
        "PSD clogging": clog_only,
        "No bypass": no_bypass,
        "Full model": base,
    }
