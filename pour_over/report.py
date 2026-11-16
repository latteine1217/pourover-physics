"""benchmark 執行報告與 artifact provenance。

What:
    把 calibration、benchmark evaluation、identifiability 三個 stage 的結果
    收斂成同一份 JSON/Markdown report。

Why:
    原本各模組各自輸出 CSV、PNG 與 terminal summary，使用者難以判斷
    哪些是本次執行產物、哪些是舊 artifact，也容易把 in-sample calibration
    誤讀成樣外 prediction。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_REPORT_DIR = Path("data/reports")
DEFAULT_JSON_PATH = DEFAULT_REPORT_DIR / "latest_benchmark_run.json"
DEFAULT_MARKDOWN_PATH = DEFAULT_REPORT_DIR / "latest_benchmark_run.md"
RUNTIME_WARN_LIMITS_S = {
    "canonical_calibration": 180.0,
    "benchmark_evaluation": 180.0,
    "identifiability": 180.0,
    "total": 300.0,
}


def _jsonable(value: Any) -> Any:
    """將 report 中可能出現的 numpy/scalar 值轉成 JSON-safe 值。"""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except (ValueError, TypeError):
            pass
    return str(value)


def artifact_record(
    path: str | Path,
    *,
    source_paths: list[str | Path] | None = None,
    kind: str = "artifact",
    label: str | None = None,
) -> dict:
    """回傳 artifact 存在性與相對 freshness 資訊。"""
    artifact = Path(path)
    sources = [Path(p) for p in (source_paths or [])]
    exists = artifact.exists()
    artifact_mtime = artifact.stat().st_mtime if exists else None
    source_mtime = max((p.stat().st_mtime for p in sources if p.exists()), default=None)
    return {
        "path": str(artifact),
        "kind": kind,
        "label": label or artifact.stem,
        "exists": exists,
        "mtime": artifact_mtime,
        "source_paths": [str(p) for p in sources],
        "source_mtime": source_mtime,
        "fresh": (exists and (source_mtime is None or artifact_mtime >= source_mtime)),
    }


def discover_figure_artifacts(
    root: str | Path = ".",
    *,
    primary_case_dir: str | Path | None = None,
) -> list[dict]:
    """找出 primary case 與全域診斷圖，不重新繪圖。

    其他 case 的結果仍會進入 benchmark metrics table，但不把它們的
    case-specific 圖放進同一份 calibration-to-transfer report。
    """
    base = Path(root)
    paths: set[Path] = set(base.glob("v60_*.png"))
    data_dir = base / "data"
    if data_dir.exists():
        case_dir = Path(primary_case_dir) if primary_case_dir is not None else None
        if case_dir is not None:
            paths.update(case_dir.glob("*_flow_fit*.png"))
            paths.update(case_dir.glob("*_thermal_video_check.png"))
        paths.update(data_dir.glob("*_identifiability_heatmap.png"))
    return [
        artifact_record(
            path,
            kind="figure",
            label=path.stem.replace("_", " "),
        )
        for path in sorted(p for p in paths if p.exists())
    ]


def _status(value: Any) -> str:
    if value is True:
        return "PASS"
    if value is False:
        return "FAIL"
    return str(value)


def _markdown(report: dict) -> str:
    lines = [
        "# Benchmark Run Report",
        "",
        f"- Run ID: `{report['run_id']}`",
        f"- Generated: `{report['generated_at']}`",
        f"- Mode: **{report['mode']}**",
        f"- Primary case: **{report.get('primary_case', 'n/a')}**",
        f"- Transfer cases: `{', '.join(report.get('transfer_cases', [])) or 'none'}`",
        f"- Overall status: **{report['overall_status']}**",
        f"- Total wall time: `{report['runtime_s']:.2f} s` "
        f"(warning limit `{report['runtime_warn_limit_s']:.0f} s`)",
        f"- Artifact status: **{report['artifact_status']}**",
        "",
        "> This report records execution provenance. Calibration and evaluation are kept "
        "as separate modes; evaluation does not refit parameters.",
        *(
            ["> This run is not held-out prediction validation."]
            if report["mode"] != "evaluation_only" else
            ["> This is evaluation-only; no optimizer or calibration write is performed."]
        ),
        "",
        "## Solver",
        "",
        f"- `rtol`: `{report['solver']['rtol']}`",
        f"- `atol`: `{report['solver']['atol']}`",
        f"- `max_step`: `{report['solver']['max_step']}`",
        "",
        "## Stages",
        "",
        "| Stage | Status | Runtime (s) | Outputs |",
        "|---|---:|---:|---|",
    ]
    for stage in report["stages"]:
        outputs = ", ".join(f"`{p}`" for p in stage.get("outputs", [])) or "—"
        lines.append(
            f"| {stage['name']} | {_status(stage['status'])} | "
            f"{stage['runtime_s']:.2f} "
            f"{'(WARN)' if stage.get('runtime_warning') else ''} | {outputs} |"
        )
    fit_timings = next(
        (stage.get("fit_stage_timings", []) for stage in report["stages"]
         if stage.get("name") == "canonical_calibration"),
        [],
    )
    if fit_timings:
        lines.extend([
            "",
            "### Calibration stage timings",
            "",
            "| Stage | Wall (s) | Process (s) | Wall/process | NFEV |",
            "|---|---:|---:|---:|---:|",
        ])
        for timing in fit_timings:
            lines.append(
                f"| `{timing['stage']}` | {timing['wall_s']:.2f} | "
                f"{timing['process_s']:.2f} | {timing['wall_over_proc']:.2f} | "
                f"{timing.get('nfev', 'n/a')} |"
            )

    lines.extend([
        "",
        "## Case results",
        "",
        "| Case | Evaluation | Status | Reduced χ² | Residual whiteness | TDS error (g/L) |",
        "|---|---|---:|---:|---:|---:|",
    ])
    for row in report.get("case_results", []):
        lines.append(
            f"| `{row['case_id']}` | {row.get('evaluation_mode', 'n/a')} | {row['status']} | "
            f"{row.get('reduced_chi2', 'n/a')} | "
            f"{_status(row.get('residual_whiteness_pass'))} | "
            f"{row.get('tds_error_gl', 'n/a')} |"
        )

    ident = report.get("identifiability", {})
    lines.extend([
        "",
        "## Identifiability",
        "",
        f"- Baseline reduced χ²: `{ident.get('baseline_reduced_chi2', 'n/a')}`",
        f"- DOF mismatches: `{ident.get('dof_mismatches', 'n/a')}`",
        f"- Slices CSV: `{ident.get('slices_csv_path', 'n/a')}`",
        f"- Heatmap: `{ident.get('heatmap_path', 'n/a')}`",
        "",
        "| Parameter | Level | In fit | Wide span |",
        "|---|---:|---:|---:|",
    ])
    for row in ident.get("judgement_rows", []):
        lines.append(
            f"| `{row['param']}` | {row['level']} | "
            f"{'yes' if row['in_fit'] else 'no'} | {row['wide_span']:.3g} |"
        )

    markdown_parent = Path(report.get("markdown_path", "data/reports/latest_benchmark_run.md")).parent
    figures = [artifact for artifact in report.get("artifacts", []) if artifact.get("kind") == "figure"]
    if figures:
        lines.extend(["", "## Analysis figures", ""])
        for figure in figures:
            figure_path = Path(figure["path"])
            relative = os.path.relpath(figure_path, start=markdown_parent).replace(os.sep, "/")
            label = figure.get("label", figure_path.stem)
            if figure.get("exists"):
                lines.extend([
                    f"### {label}",
                    "",
                    f"[Open full-size image]({relative})",
                    "",
                    f"![{label}]({relative})",
                    "",
                ])
            else:
                lines.extend([f"- `{label}`: missing (`{figure_path}`)", ""])

    lines.extend(["", "## Artifacts", "", "| Kind | Path | Exists | Fresh |", "|---|---|---:|---:|"])
    for artifact in report.get("artifacts", []):
        lines.append(
            f"| {artifact.get('kind', 'artifact')} | `{artifact['path']}` | "
            f"{_status(artifact['exists'])} | "
            f"{_status(artifact['fresh'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_benchmark_report(
    *,
    run_id: str,
    runtime_s: float,
    solver: dict,
    stages: list[dict],
    case_results: list[dict],
    identifiability: dict,
    artifacts: list[dict],
    mode: str = "primary_calibration+transfer_evaluation",
    primary_case: str | None = None,
    transfer_cases: list[str] | None = None,
    runtime_warn_limits_s: dict[str, float] | None = None,
    json_path: str | Path = DEFAULT_JSON_PATH,
    markdown_path: str | Path = DEFAULT_MARKDOWN_PATH,
) -> dict:
    """寫入單一 benchmark report，並回傳可序列化的 report dict。"""
    case_pass = all(row.get("status") == "PASS" for row in case_results)
    stage_pass = all(stage.get("status") in ("PASS", "SKIP") for stage in stages)
    limits = dict(RUNTIME_WARN_LIMITS_S)
    if runtime_warn_limits_s is not None:
        limits.update(runtime_warn_limits_s)
    for stage in stages:
        limit = limits.get(str(stage.get("name")))
        stage["runtime_warn_limit_s"] = limit
        stage["runtime_warning"] = bool(
            limit is not None and float(stage.get("runtime_s", 0.0)) > limit
        )
    artifact_status = (
        "PASS" if all(a.get("exists") and a.get("fresh") for a in artifacts)
        else "WARN"
    )
    report = {
        "schema_version": 1,
        "run_id": run_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "primary_case": primary_case,
        "transfer_cases": list(transfer_cases or []),
        "overall_status": "PASS" if case_pass and stage_pass else "FAIL",
        "runtime_s": float(runtime_s),
        "runtime_warn_limit_s": limits.get("total"),
        "runtime_warning": float(runtime_s) > limits.get("total", float("inf")),
        "artifact_status": artifact_status,
        "markdown_path": str(markdown_path),
        "json_path": str(json_path),
        "solver": _jsonable(solver),
        "stages": _jsonable(stages),
        "case_results": _jsonable(case_results),
        "identifiability": _jsonable(identifiability),
        "artifacts": _jsonable(artifacts),
    }
    json_out = Path(json_path)
    markdown_out = Path(markdown_path)
    json_out.parent.mkdir(parents=True, exist_ok=True)
    markdown_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown_out.write_text(_markdown(report), encoding="utf-8")
    return report
