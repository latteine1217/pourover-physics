"""
pour_over 套件入口點。

使用方式：
    uv run python -m pour_over
    uv run python -m pour_over benchmark
    uv run python -m pour_over evaluate
    uv run python -m pour_over calibrate

預設輸出（5 張圖）：
    v60_simulation.png  — 流體診斷（水位/流量/體積/旁路/k衰減/飽和度）
    v60_tds.png         — 萃取品質（床濃度/出口濃度/TDS/EY）
    v60_grind.png       — 三種研磨度綜合對比（流體 + 萃取）
    v60_thermal.png     — 三種水溫熱力學對比
    data/kinu_29_light/4:12/kinu29_light_20g_flow_fit.png
                        — 實測流動擬合展示圖（canonical kinu29 4:12，影片版量測；F10）

CLI 子命令：
    benchmark           — 依序執行 formal fit、benchmark suite、identifiability
    evaluate            — 只使用既有 calibrated summary，不進行 refit
    calibrate           — 只重跑 canonical calibration
"""

import argparse
import time
from datetime import datetime, timezone
from pathlib import Path

from .core import simulate_brew, print_summary
from .showcase_state import latest_calibrated_params, latest_protocol
from .viz import plot_results, plot_tds, compare_grind, compare_thermal
from .analysis import find_optimal_grind
from .benchmark import (
    DEFAULT_BENCHMARK_CASES,
    _load_measured_benchmark_state,
    run_benchmark_suite,
)
from .identifiability import analyze_fit_identifiability
from .fitting import fit_measured_benchmark, generate_measured_flow_fit_artifacts
from .calibrated_state import (
    DEFAULT_MEASURED_FLOW_CSV,
    DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
)
from .fit_config import SOLVER_FINE
from .report import artifact_record, discover_figure_artifacts, write_benchmark_report


# 專案展示流程的沖煮時間上限；低階 API 仍可明確傳入自訂時間窗。
SHOWCASE_T_END_S = 180.0
REPORT_PRIMARY_CASE_DIR = Path(DEFAULT_MEASURED_FLOW_CSV).parent
REPORT_PRIMARY_CASE_ID = "kinu29/4:12"


def run_showcase() -> None:
    """
    執行原本的展示型主流程。

    Why:
        保持 `uv run python -m pour_over` 的既有行為不變，
        避免新增 CLI 子命令後破壞既有使用者工作流。

    展示基準（F6，2026-09-24）：五張根目錄圖一律以**最新 calibrated state**
    為中心（`showcase_state.latest_calibrated_params()` + 量測注水曲線），
    不再用 `V60Params()` 的通用預設。舊行為會讓 `v60_simulation.png` /
    `v60_tds.png` 展示一組沒有任何量測支持的參數，而同一頁的 compare 圖
    卻是 calibrated 的——同一份文件展示兩個不同模型（AGENTS.md §2.4、§7）。
    """
    protocol = latest_protocol()
    params = latest_calibrated_params()

    # ── 1. calibrated 模擬：流體診斷 + 萃取品質 ──────────────────────────────
    print("=== Calibrated V60 手沖模擬（kinu29 4:12 baseline，影片版量測）===")
    results = simulate_brew(params, protocol, t_end=SHOWCASE_T_END_S)
    print_summary(results, label="Calibrated Kinu 29, light, 20 g")
    plot_results(
        results,
        title="V60 Calibrated Brew — Kinu 29, Light Roast, 20 g",
        save_as="v60_simulation.png",
    )
    plot_tds(results)

    # ── 2. 研磨度綜合對比（流體 + 萃取）──────────────────────────────────────
    print("\n=== 研磨度綜合對比 ===")
    compare_grind(protocol)

    # ── 3. 熱力學耦合：水溫對比 ──────────────────────────────────────────────
    print("\n=== 熱力學耦合：水溫對比 ===")
    compare_thermal(protocol)

    # ── 4. 最佳研磨度搜尋 ────────────────────────────────────────────────────
    print("\n=== 最佳研磨度搜尋（SCA 黃金杯目標）===")
    find_optimal_grind(protocol)

    # ── 5. 量測流動擬合展示產物 ──────────────────────────────────────────────
    print("\n=== 量測流動擬合（含 wetbed χ 校準）===")
    generate_measured_flow_fit_artifacts(verbose=True)


def run_benchmark_command(
    *,
    all_cases: bool = False,
    verbose: bool = True,
    mode: str = "primary_calibration+transfer_evaluation",
    refit_canonical: bool = True,
    evaluate: bool = True,
    run_identifiability: bool = True,
) -> None:
    """
    執行 measured benchmark pipeline；依 mode 決定是否校準、評估與分析。

    What:
        1. `fit_measured_benchmark()`：更新 canonical case 的 calibrated summary / plot
        2. `run_benchmark_suite()`：檢查 regression gates
           （`all_cases=True` 時跑四個 measured case，否則只跑 canonical）
        3. `analyze_fit_identifiability()`：輸出局部 Δχ² slices 與 heatmap

    Why:
        讓 calibration、evaluation 與 identifiability 有明確的執行邊界，
        又保留原本 `benchmark` 一次完成完整流程的工作流。

    solver 一律由 `fitting.SOLVER_COARSE / SOLVER_FINE` 決定，CLI 不再暴露
    `--ident-n-eval`：舊版讓 identifiability 用自己的 n_eval，於是它的 Δloss
    與 fitting 的 loss 其實來自不同的數值解析度（AUD）。
    """
    run_started = time.perf_counter()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stages: list[dict] = []

    canonical_summary = str(DEFAULT_MEASURED_FLOW_FIT_SUMMARY)
    canonical_stem = canonical_summary[:-len("_summary.csv")] \
        if canonical_summary.endswith("_summary.csv") else canonical_summary
    fit_details = {}
    primary_params = None
    if refit_canonical:
        print("=== Measured Benchmark Fit ===")
        stage_started = time.perf_counter()
        fit_info = fit_measured_benchmark(verbose=verbose)
        primary_params = fit_info[0] if isinstance(fit_info, tuple) else None
        fit_details = fit_info[1] if isinstance(fit_info, tuple) else {}
        stages.append({
            "name": "canonical_calibration",
            "status": "PASS",
            "runtime_s": time.perf_counter() - stage_started,
            "outputs": [
                canonical_summary,
                f"{canonical_stem}.png",
                f"{canonical_stem}_residuals.png",
                f"{canonical_stem}_retention.png",
            ],
            "fit_live_param_names": fit_details.get("fit_live_param_names", ""),
            "fit_stage_timings": fit_details.get("stage_timings", []),
        })
    elif not Path(canonical_summary).exists():
        raise FileNotFoundError(
            "evaluation mode 不允許自動 refit；找不到 canonical summary："
            f" {canonical_summary}。請先執行 `benchmark`。"
        )
    else:
        stages.append({
            "name": "canonical_calibration",
            "status": "SKIP",
            "runtime_s": 0.0,
            "outputs": [canonical_summary],
            "note": "evaluation mode：不重新擬合",
        })
        primary_params, _ = _load_measured_benchmark_state(
            DEFAULT_MEASURED_FLOW_CSV,
            DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
            refit=False,
            verbose=verbose,
        )

    benchmark_result = None
    if evaluate:
        print("\n=== Regression Gates ===")
        stage_started = time.perf_counter()
        benchmark_result = run_benchmark_suite(
            cases=list(DEFAULT_BENCHMARK_CASES) if all_cases else None,
            refit=False,
            verbose=verbose,
            transfer_source=primary_params,
        )
        stages.append({
            "name": "benchmark_evaluation",
            "status": "PASS" if benchmark_result["overall_pass"] else "FAIL",
            "runtime_s": time.perf_counter() - stage_started,
            "outputs": [benchmark_result["benchmark_csv_path"]],
        })

    ident_result = None
    if run_identifiability:
        print("\n=== Local Identifiability ===")
        stage_started = time.perf_counter()
        ident_result = analyze_fit_identifiability(refit=False, verbose=verbose)
        stages.append({
            "name": "identifiability",
            "status": "PASS",
            "runtime_s": time.perf_counter() - stage_started,
            "outputs": [ident_result["slices_csv_path"], ident_result["heatmap_path"]],
        })

    case_results = [] if benchmark_result is None else [
        {
            "case_id": row["case_id"],
            "status": row["status"],
            "reduced_chi2": row["reduced_chi2"],
            "residual_whiteness_pass": row["residual_whiteness_pass"],
            "tds_error_gl": row.get("tds_error_gl"),
            "evaluation_mode": row.get("evaluation_mode", "case_calibrated"),
        }
        for row in benchmark_result["rows"]
    ]
    ident_rows = [] if ident_result is None else ident_result.get("judgement_rows", [])
    ident_report = {
        "baseline_reduced_chi2": (
            None if ident_result is None else ident_result.get("baseline_reduced_chi2")
        ),
        "dof_mismatches": sum(1 for row in ident_rows if row.get("dof_mismatch")),
        "slices_csv_path": None if ident_result is None else ident_result["slices_csv_path"],
        "heatmap_path": None if ident_result is None else ident_result["heatmap_path"],
        "judgement_rows": ident_rows,
    }
    artifacts = [artifact_record(
        DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
        source_paths=[DEFAULT_MEASURED_FLOW_CSV],
    )]
    if benchmark_result is not None:
        artifacts.append(artifact_record(
            benchmark_result["benchmark_csv_path"],
            source_paths=[row["csv_path"] for row in benchmark_result["rows"]],
        ))
    if refit_canonical:
        artifacts.extend(
            artifact_record(path, source_paths=[DEFAULT_MEASURED_FLOW_FIT_SUMMARY])
            for path in (
                f"{canonical_stem}.png",
                f"{canonical_stem}_residuals.png",
                f"{canonical_stem}_retention.png",
            )
        )
    if ident_result is not None:
        artifacts.extend([
            artifact_record(ident_result["slices_csv_path"]),
            artifact_record(ident_result["heatmap_path"]),
        ])
    figure_artifacts = discover_figure_artifacts(primary_case_dir=REPORT_PRIMARY_CASE_DIR)
    artifacts.extend(figure_artifacts)
    primary_row_id = f"{REPORT_PRIMARY_CASE_DIR.parent.name}_{REPORT_PRIMARY_CASE_DIR.name}"
    transfer_cases = [row["case_id"] for row in case_results if row["case_id"] != primary_row_id]
    report = write_benchmark_report(
        run_id=run_id,
        runtime_s=time.perf_counter() - run_started,
        solver=SOLVER_FINE,
        stages=stages,
        case_results=case_results,
        identifiability=ident_report,
        artifacts=artifacts,
        mode=mode,
        primary_case=REPORT_PRIMARY_CASE_ID,
        transfer_cases=transfer_cases,
    )
    print(f"\n=== Unified Run Report ===")
    print(f"  status      : {report['overall_status']}")
    print(f"  report json : data/reports/latest_benchmark_run.json")
    print(f"  report md   : data/reports/latest_benchmark_run.md")


def build_parser() -> argparse.ArgumentParser:
    """
    建立 CLI parser。

    Why:
        子命令應明確表達 intent，而不是把所有流程都塞進無參數主入口。
    """
    parser = argparse.ArgumentParser(
        prog="python -m pour_over",
        description="V60 手沖物理模擬與量測 benchmark 工具。",
    )
    subparsers = parser.add_subparsers(dest="command")

    bench = subparsers.add_parser(
        "benchmark",
        help="依序執行 formal fit、benchmark suite 與 identifiability 分析。",
    )
    bench.add_argument(
        "--all-cases",
        action="store_true",
        help="benchmark suite 跑全部四個 measured case（預設只跑 canonical case）。",
    )
    bench.add_argument(
        "--quiet",
        action="store_true",
        help="減少 fitting / benchmark 過程輸出。",
    )

    evaluate = subparsers.add_parser(
        "evaluate",
        help="只載入既有 calibrated summary，執行 evaluation；禁止自動 refit。",
    )
    evaluate.add_argument(
        "--all-cases",
        action="store_true",
        help="evaluation suite 跑全部 measured case。",
    )
    evaluate.add_argument(
        "--quiet",
        action="store_true",
        help="減少 benchmark / identifiability 過程輸出。",
    )

    calibrate = subparsers.add_parser(
        "calibrate",
        help="只重新校準 canonical case，不執行 benchmark 或 identifiability。",
    )
    calibrate.add_argument(
        "--quiet",
        action="store_true",
        help="減少 fitting 過程輸出。",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """
    CLI 入口。

    What:
        無子命令 → 跑既有 showcase 流程。
        `benchmark` → 跑 measured benchmark 全套檢查。
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "benchmark":
        run_benchmark_command(
            all_cases=bool(args.all_cases),
            verbose=not bool(args.quiet),
        )
        return
    if args.command == "evaluate":
        run_benchmark_command(
            all_cases=bool(args.all_cases),
            verbose=not bool(args.quiet),
            mode="evaluation_only",
            refit_canonical=False,
        )
        return
    if args.command == "calibrate":
        run_benchmark_command(
            verbose=not bool(args.quiet),
            mode="calibration_only",
            evaluate=False,
            run_identifiability=False,
        )
        return

    run_showcase()


if __name__ == "__main__":
    main()
