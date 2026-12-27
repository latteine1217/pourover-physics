# Pour-Over

**A measurement-constrained physics model of V60 coffee brewing**

A coupled reduced-order model for studying how pouring becomes outflow, solute release, and cup temperature. The model combines porous-media hydraulics, measured particle-size distributions, and multi-node heat balances so that brewing curves and their underlying physical assumptions can be tested together.

[Model and assumptions](docs/model.md) · [Reproducibility and calibration](docs/reproducibility.md) · [Literature map](docs/literature_map.md)

## Research scope

Pour-over brewing couples water retention, unsaturated drainage, diffusion within coffee particles, and heat exchange with the equipment. This project represents those processes as coupled ordinary differential equations. Measured recipes and particle-size distributions provide the inputs; outputs include volume, flow rate, retained water, temperature, total dissolved solids (TDS), and extraction yield (EY).

The **reduced-order porous-media model** describes a complete brew through explicit mechanisms and a small set of closure parameters. It does not resolve the three-dimensional flow field inside the bed. Its intended uses are mechanism analysis, comparison with measurements, and exploration near calibrated conditions. Prediction across recipes still requires independent experimental validation.

## Model architecture

| Module | Physical description | Measurement constraints |
|---|---|---|
| Hydraulics | Darcy flow, capillary retention, unsaturated relative permeability, and separate throat and deposition clogging | Pour and outflow curves, stop time, bed height |
| Extraction | Broken-shell and particle-core release in each measured PSD bin, coupled to layered solute transport | Particle-size and shape distributions, final TDS |
| Heat transfer | Heat exchange among the slurry, dripper, server, and surroundings | Equipment mass, water temperature, server temperature series or a single cup reading |

Temperature affects flow through viscosity and extraction through diffusivity and solubility. Calibration proceeds through hydraulics, heat transfer, and extraction in stages. Measured inputs remain fixed to limit compensation for errors in one module by parameters in another.

See the model documentation for [release laws](docs/model.md#release-laws), the [particle-size distribution contract](docs/model.md#particle-size-distribution), and fixed assumptions.

## Comparison with a measured brew

The reference brew uses 20 g of light-roast coffee at Kinu setting 29 (`kinu29/4:12`). Results below come from the current [calibration summary](data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_summary.csv).

### Cup-level results

| Quantity | Measured | Model | Difference |
|---|---:|---:|---|
| Outflow stop time | 120.9 s | 121.1 s | About 0.2 s later |
| Final cup temperature | 75.0 °C | 74.6 °C | About 0.4 °C lower |
| Coffee concentration (TDS) | 11.56 g/L | 11.60 g/L | About 0.04 g/L higher |

Stop time is defined by the server liquid level approaching a plateau. Cup temperatures are compared at the same reading time (132 s). TDS is the mass of dissolved solids per litre of coffee; the model comparison uses the measured final beverage volume.

**These results follow calibration to this brew.** Each case has one TDS observation and one adjustable extraction parameter. A small concentration difference therefore does not establish predictive accuracy for a new recipe.

### Agreement throughout the brew

Similar final values can conceal errors along the way. Outflow and temperature are also checked over time:

| Check | Reference result | Interpretation |
|---|---|---|
| Outflow curve mismatch | RMSE 2.65 mL | Overall mismatch at fitted observation times, not the largest error |
| Server temperature mismatch | RMSE 0.93 °C | Only 6 readings that pass observation screening, with at least 150 mL in the server |
| Known timing discrepancy | Second-pour outflow arrives about 2–4 s early | A small overall mismatch still leaves a local timing error unresolved |

RMSE is the root mean square error, a summary of mismatch across observation times. It is not a bound on the error at every instant.

### Coverage of the checks

Three brews have video-based measurements; a fourth uses a hand log with suspected outflow-reading bias. When calibrated separately, the reference Kinu 29 brew and the Kinu 28 brew pass the specified checks, while the Kinu 27 brew retains a systematic pattern in its residuals.

The [benchmark report](data/reports/latest_benchmark_run.md) evaluates transfer separately: it applies the reference brew's calibrated closure parameters to the other cases while retaining their measured inputs and particle-size distributions. Only the reference case passes; all three transfer cases fail one or more checks. The full suite does not yet pass, and calibration agreement does not establish predictive accuracy for new brews. See the [benchmark results, metric definitions, and diagnostic figures](docs/reproducibility.md#calibration-report-and-diagnostics) for details.

## Quick start

Requires Python ≥ 3.13 and [uv](https://docs.astral.sh/uv/). Install dependencies from the project root:

```bash
uv sync
```

### Local V60 simulator

Run `uv run python -m pour_over.web` from the project root and open [127.0.0.1:8765](http://127.0.0.1:8765/). The Traditional Chinese interface runs locally with two tabs (**沖煮模擬** and **粒徑分析**). Press Ctrl+C in the terminal to stop the service.

The **沖煮模擬** tab replays the Kinu 29 4:12 video case by default with its preprocessed second-by-second input, saved calibration, and a compact preview of the active particle-size distribution. The timeline approximates each pour with a constant rate. Select a segment using its volume button or timeline bar to move both plot cursors to its start and edit its settings. Selection alone leaves the replay active. On desktop, drag a segment to change its start time.

Changing the water temperature or pour schedule triggers a segmented simulation 350 ms after the last valid edit. The plots, measurements and reading notes stay on screen under **上次結果** until the new result arrives. If an input is invalid, correct the highlighted field to resume automatic updates. Select **模擬分段注水** to run the displayed schedule immediately. **重置基準** restores the exact replay, baseline particle-size distribution, and measurement overlay.

Move across either plot, touch a point or use the time slider with the arrow keys to inspect both plots at the nearest simulated time. The legends show input, cup volume, retained water, slurry temperature and server temperature. **實測點** toggles the measurement markers during replay. Expand **讀值說明** for the reading times and TDS denominators.

The **粒徑分析** tab loads the Kinu 29 4:12 raw particle export by default and supports two local workflows:

- **CSV 匯入**：Accepts coffeegrindsize `PSD_export_data.csv` files (drag-and-drop or file picker, up to 4 MB, processed statelessly in an isolated temporary directory). Summary metrics report all-sample `particle_count`, `d32`, and `Dv50` alongside the model-adopted `d32` and `Dv50` computed from the `0.075–3.00 mm` bins, plus equivalent-sphere excluded volume shares below `0.075 mm` and at or above `3.00 mm` before applying so large clumps are visible. Direct CSV imports estimate the area-equivalent detection floor (`2√(A/π)/px_per_mm`) using an explicit `5 px²` default assumption rather than the sample minimum. The 9-bin distribution normalizes fractions over in-range particles, preserves empty bins, toggles between volume and number shares on equal-width categorical bars, and flags bins whose lower edge falls below the detection floor.
- **照片分析**：Accepts local PNG or JPEG grind photos (up to 16 MB, validated with Pillow and processed statelessly in memory using the vendored Qt-free core from [coffeegrindsize](pour_over/coffeegrindsize/NOTICE.md)). Draw a reference line with a known physical length or enter `px/mm` directly (zoom and pan preserve original pixel coordinates), optionally select a polygon ROI for large images, preview thresholding, detect particles with the upstream default algorithm parameters (carrying the `min_surface` setting into the distribution floor and censored-bin flags), erase misdetections, export a standard raw `PSD_export_data.csv`, or send the detected particles directly into **CSV 匯入** for distribution analysis.

Uploaded or photo-derived distributions stay in preview until you select **套用至沖煮** and the latest simulation succeeds; failed validations, network errors, or stale responses leave the committed PSD, source card, comparison, and brew outputs unchanged. When active, the brew source card and disclosure report the model-adopted `d32`, `Dv50`, and in-range particle count, and each metric shows a same-recipe comparison against the baseline Kinu 29 PSD at the same water temperature, segmented constant-rate pours, and 180 s reading time so replay-versus-segmented differences are not attributed to particle size. Custom-PSD simulations rebuild the bin-resolved geometry and `k_beta` prior from the raw particles while holding the Kinu 29 calibrated permeability `k` and tortuosity `τ_tort` fixed: this mainly affects extraction (TDS and EY), while flow-rate and stop-time response to grind size is limited, and runs remain uncalibrated exploratory scenarios. Select **退回基準粒徑** to return to the baseline PSD while keeping custom pour edits, or **重置基準** to restore the exact video replay.

The replay reads cup volume, TDS and extraction yield at the last valid volume observation (125 s) and cup temperature at 132 s. Calibration TDS uses measured cup volume. Simulated TDS estimates concentration from cumulative solute mass at the bed outlet divided by predicted cup volume after outflow lag.

Custom scenarios report values at 180 s. A valid cup requires more than 2 mL and peak cup outflow above 0.05 mL/s. Below either threshold the interface omits stop time, cup temperature and TDS. If drainage is still in progress, it omits TDS because some outlet solute has yet to reach the cup. The dose and equipment stay fixed. Use these scenarios to explore the model near the reference recipe; accuracy for new recipes or grinds requires independent validation.

### Python API

Simulate 180 seconds with the built-in light-roast defaults:

```python
from pour_over import V60Params, RoastProfile, PourProtocol, simulate_brew

params = V60Params.for_roast(RoastProfile.LIGHT)
results = simulate_brew(params, PourProtocol.standard_v60(), t_end=180)
print(f"TDS = {results['TDS_gl'][-1]:.1f} g/L, EY = {results['EY_pct'][-1]:.1f}%")
```

This example demonstrates the API. For replaying the calibrated reference brew, fitting your own measurements, and running the benchmark, see [Reproducibility and calibration](docs/reproducibility.md).

Measured-case evaluation shares one χ² implementation across calibration, benchmarks, and identifiability analysis. Benchmark replay and plotting scenarios also share the same calibration-summary restoration rules; see [code organization](docs/reproducibility.md#code-and-data-organization) for module responsibilities.

## Scope and limitations

- **Generalization:** New pour schedules and water temperatures have not been validated against new measured brews. Transferring extraction parameters between cases produces TDS errors of up to about 2.7 g/L.
- **Particle-size measurements:** The absolute PSD scale retains approximately ±45% systematic uncertainty. Repeat scans at one setting can differ more than neighbouring settings; the current data cannot resolve small grind changes. Permeability is calibrated per case.
- **Timing and thermal structure:** Second-pour outflow arrives about 2–4 s early. Early heat coupling below about 150 mL in the server is insufficiently represented, and those temperature readings are excluded from fitting.
- **Parameter interpretation:** `τ_wet` should not be treated as a directly measured wetting time. Reported confidence intervals hold the other parameters fixed and underestimate joint uncertainty.

See [Model applicability](docs/model.md#model-applicability) for the full assumptions and diagnostics.

## Documentation and data

| Resource | Contents |
|---|---|
| [Model and assumptions](docs/model.md) | Equations, PSD contract, parameter roles, and limitations |
| [Reproducibility and calibration](docs/reproducibility.md) | Simulation, data preparation, fitting, benchmarks, and code organization |
| [Measurement workflow](tools/video/README.md) | Frame-by-frame video readings and observation construction |
| [Literature map](docs/literature_map.md) | Sources and evidence strength for each closure |
| [Reference case data](data/kinu_29_light/4:12/) | Measured curves, PSD, calibration summaries, and diagnostic figures |

Model development, rejected mechanisms, and experiments are recorded in the [experiment log](docs/experiment_log.md); its `[BASELINE]` section defines the current reference. Raw videos and photographs are not version-controlled. Traceable readings are retained under `data/<case>/video/`.

## License

[MIT License](LICENSE)
