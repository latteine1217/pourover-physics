# Benchmark Run Report

- Run ID: `20261112T084908Z`
- Generated: `2026-11-12T08:49:50.317052+00:00`
- Mode: **evaluation_only**
- Primary case: **kinu29/4:12**
- Transfer cases: `kinu_27_light_4:12, kinu_28_light_4:20, kinu_29_light_4:11`
- Overall status: **FAIL**
- Total wall time: `42.21 s` (warning limit `300 s`)
- Artifact status: **PASS**

> This report records execution provenance. Calibration and evaluation are kept as separate modes; evaluation does not refit parameters.
> This is evaluation-only; no optimizer or calibration write is performed.

## Solver

- `rtol`: `1e-07`
- `atol`: `1e-09`
- `max_step`: `0.5`

## Stages

| Stage | Status | Runtime (s) | Outputs |
|---|---:|---:|---|
| canonical_calibration | SKIP | 0.00  | `data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_summary.csv` |
| benchmark_evaluation | FAIL | 1.09  | `data/benchmark_suite_summary.csv` |
| identifiability | PASS | 40.84  | `data/kinu29_fit_identifiability_slices.csv`, `data/kinu29_fit_identifiability_heatmap.png` |

## Case results

| Case | Evaluation | Status | Reduced χ² | Residual whiteness | TDS error (g/L) |
|---|---|---:|---:|---:|---:|
| `kinu_29_light_4:12` | transfer_from_primary | PASS | 0.374895361399381 | PASS | 0.042963865449651806 |
| `kinu_27_light_4:12` | transfer_from_primary | FAIL | 2.815333902464534 | PASS | 1.6249588433858442 |
| `kinu_28_light_4:20` | transfer_from_primary | FAIL | 3.5797415543765254 | FAIL | -0.47487285449316374 |
| `kinu_29_light_4:11` | transfer_from_primary | FAIL | 11.40306253983678 | FAIL | 1.8154201920781539 |

## Identifiability

- Baseline reduced χ²: `0.374895361399381`
- DOF mismatches: `0`
- Slices CSV: `data/kinu29_fit_identifiability_slices.csv`
- Heatmap: `data/kinu29_fit_identifiability_heatmap.png`

| Parameter | Level | In fit | Wide span |
|---|---:|---:|---:|
| `k` | hard | yes | 134 |
| `k_beta` | medium | no | 1.55 |
| `wetbed_rev_gain` | weak | no | 0.997 |
| `sat_rel_perm_exp` | medium | yes | 3.43 |
| `psi` | medium | no | 1.28 |
| `tau_lag_s` | weak | no | 0.217 |
| `tau_wet_s` | medium | yes | 1.12 |
| `tau_tort` | hard | yes | 6.22 |

## Analysis figures

### kinu29 fit identifiability heatmap

[Open full-size image](../kinu29_fit_identifiability_heatmap.png)

![kinu29 fit identifiability heatmap](../kinu29_fit_identifiability_heatmap.png)

### kinu29 thermal identifiability heatmap

[Open full-size image](../kinu29_thermal_identifiability_heatmap.png)

![kinu29 thermal identifiability heatmap](../kinu29_thermal_identifiability_heatmap.png)

### kinu29 light 20g flow fit

[Open full-size image](../kinu_29_light/4:12/kinu29_light_20g_flow_fit.png)

![kinu29 light 20g flow fit](../kinu_29_light/4:12/kinu29_light_20g_flow_fit.png)

### kinu29 light 20g flow fit residuals

[Open full-size image](../kinu_29_light/4:12/kinu29_light_20g_flow_fit_residuals.png)

![kinu29 light 20g flow fit residuals](../kinu_29_light/4:12/kinu29_light_20g_flow_fit_residuals.png)

### kinu29 light 20g flow fit retention

[Open full-size image](../kinu_29_light/4:12/kinu29_light_20g_flow_fit_retention.png)

![kinu29 light 20g flow fit retention](../kinu_29_light/4:12/kinu29_light_20g_flow_fit_retention.png)

### kinu29 light 20g thermal video check

[Open full-size image](../kinu_29_light/4:12/kinu29_light_20g_thermal_video_check.png)

![kinu29 light 20g thermal video check](../kinu_29_light/4:12/kinu29_light_20g_thermal_video_check.png)

### v60 grind

[Open full-size image](../../v60_grind.png)

![v60 grind](../../v60_grind.png)

### v60 optimal grind

[Open full-size image](../../v60_optimal_grind.png)

![v60 optimal grind](../../v60_optimal_grind.png)

### v60 simulation

[Open full-size image](../../v60_simulation.png)

![v60 simulation](../../v60_simulation.png)

### v60 tds

[Open full-size image](../../v60_tds.png)

![v60 tds](../../v60_tds.png)

### v60 thermal

[Open full-size image](../../v60_thermal.png)

![v60 thermal](../../v60_thermal.png)


## Artifacts

| Kind | Path | Exists | Fresh |
|---|---|---:|---:|
| artifact | `data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_summary.csv` | PASS | PASS |
| artifact | `data/benchmark_suite_summary.csv` | PASS | PASS |
| artifact | `data/kinu29_fit_identifiability_slices.csv` | PASS | PASS |
| artifact | `data/kinu29_fit_identifiability_heatmap.png` | PASS | PASS |
| figure | `data/kinu29_fit_identifiability_heatmap.png` | PASS | PASS |
| figure | `data/kinu29_thermal_identifiability_heatmap.png` | PASS | PASS |
| figure | `data/kinu_29_light/4:12/kinu29_light_20g_flow_fit.png` | PASS | PASS |
| figure | `data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_residuals.png` | PASS | PASS |
| figure | `data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_retention.png` | PASS | PASS |
| figure | `data/kinu_29_light/4:12/kinu29_light_20g_thermal_video_check.png` | PASS | PASS |
| figure | `v60_grind.png` | PASS | PASS |
| figure | `v60_optimal_grind.png` | PASS | PASS |
| figure | `v60_simulation.png` | PASS | PASS |
| figure | `v60_tds.png` | PASS | PASS |
| figure | `v60_thermal.png` | PASS | PASS |
