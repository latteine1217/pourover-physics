# Reproducibility and calibration

[Project overview](../README.md) · [Model and assumptions](model.md)

Run all commands from the project root. Python requirements and dependencies are defined in [pyproject.toml](../pyproject.toml), with versions recorded in `uv.lock`. The [experiment log's `[BASELINE]`](experiment_log.md#baseline-current) identifies the current calibration and its artifacts.

## Installation and checks

```bash
uv sync --locked
uv run python -m compileall pour_over
uv run python -m unittest discover -s tests
```

Tests cover conservation, PSD invariants, fitting objectives, and observation lag. Passing unit tests does not imply that the four-case benchmark passes.

## Simulation and replay

Built-in roast defaults provide an introduction to the API; the overview example uses a 180 s horizon. To replay the current reference case with its calibrated parameters and measured pour schedule:

```python
from pour_over import simulate_brew
from pour_over.showcase_state import latest_calibrated_params, latest_protocol

params = latest_calibrated_params()
protocol = latest_protocol()
results = simulate_brew(params, protocol, t_end=180)
```

`results` includes outflow volume `v_out_ml`, slurry temperature `T_C`, concentration `TDS_gl`, extraction yield `EY_pct`, fast/slow contributions, and per-bin solute masses. Simulated `TDS_gl` and the calibration report's TDS comparison use different volume denominators: the latter uses measured final beverage volume. They are not interchangeable error metrics.

### Showcase figures and CLI

```bash
uv run python -m pour_over
```

This loads the calibrated state, generates `v60_simulation.png`, `v60_tds.png`, `v60_grind.png`, and `v60_thermal.png`, runs a grind search, and refits the reference case, writing its summary and diagnostic figures. The showcase uses the project-default 180 s brew horizon.

**Refitting overwrites the corresponding calibration artifacts.** To inspect existing results, use the [calibration report and diagnostics](#calibration-report-and-diagnostics). To replay without refitting, use `latest_calibrated_params()`.

## Local V60 web simulator

The local web interface wraps the calibrated reference case, raw PSD processing, and offline grind-photo analysis in a single localhost service without modifying the underlying ODE model or calibration files.

### Startup and endpoints

Start the server from the project root (press Ctrl+C to stop):

```bash
uv run v60
```

The command loads the calibrated state, prints the address, and opens the default browser once the server is listening (`--no-browser` disables this). It tries port 8765 first and then the following ports, 20 in total; `--port N` uses only port `N` and exits with an error if it is taken. `uv run python -m pour_over.web` is equivalent and accepts the same options.

The server binds exclusively to `127.0.0.1`, rejects non-local `Host` or `Origin` headers (HTTP 403), sends `Cache-Control: no-store` and a strict Content Security Policy, and never accepts client file paths. Uploaded CSVs are processed statelessly inside a per-request temporary directory that is removed after the response; uploaded photos are decoded and processed in memory.

| Endpoint | Limits and concurrency | Role |
|---|---|---|
| `GET /`, `/app.css`, `/app.js` | Local static assets | Traditional Chinese web UI (**沖煮模擬** and **粒徑分析** tabs) |
| `GET /baseline` | Cached at startup | Preprocessed Kinu 29 4:12 video replay, saved calibration, and accepted measurement markers |
| `GET /psd` | Cached at startup | Baseline Kinu 29 4:12 raw PSD summary and 9-bin distribution |
| `POST /simulate` | JSON ≤ 4 KiB; shared 4-slot semaphore | Segmented constant-rate simulation with baseline Kinu 29 PSD (optional `remove_at` dripper-removal time) |
| `POST /psd` | JSON ≤ 4 MiB, ≤ 50,000 rows; shared 4-slot semaphore | Validate raw particle CSV and return summary + 9-bin preview |
| `POST /simulate-psd` | JSON ≤ 4 MiB, ≤ 50,000 rows; shared 4-slot semaphore | Rebuild bin geometry + `k_beta` prior, run custom-PSD simulation, and return same-recipe baseline comparison |
| `POST /photo/threshold`, `POST /photo/detect` | PNG/JPEG ≤ 16 MiB (JSON ≤ 22 MiB); separate 2-slot semaphore | Offline thresholding and particle detection via vendored [coffeegrindsize](../pour_over/coffeegrindsize/NOTICE.md) core (does not block brew simulation) |

Overloaded requests return HTTP 503.

### Video baseline and recipe editing (沖煮模擬)

Opening the page loads **影片基準 · 逐秒重播** (`GET /baseline`) for Kinu 29 4:12 (20 g light roast, `92 °C`, preprocessed second-by-second pour curve). The page reads top to bottom: a conditions row (**水溫**, the active PSD under **粒徑來源** with its name and a mini distribution, and **移開濾杯**), the **注水時間軸**, and the result card. The result card shows **杯量**, **TDS**, and **萃取率** as primary values and **停流** and **杯溫** as secondary values; in custom runs each value sits beside the video baseline's measurement (**基準杯（實測）** | **這杯**). On narrow screens a sticky row keeps cup volume, TDS, and EY visible while editing.

- **Selecting and editing pours (注水時間軸):** The timeline is the only recipe editor. It approximates the five baseline pours with constant-rate segments, each drawn as a block whose width is its duration and whose label is its volume; total volume and mean flow rate appear in the timeline header. Selecting a block moves both plot cursors (`Volume (mL)` and `Temperature (°C)`) to that segment's start without leaving video replay and shows its **開始 (s)**, **持續 (s)**, and **水量 (mL)** fields with **刪除此段** below the timeline. On desktop (`≥ 841 px`, mouse pointer), dragging a block shifts its start time, and dragging its left or right handle moves the start or end while the other end stays fixed, within neighbouring-segment and `180 s` bounds; cancelling a drag restores the previous timing. With keyboard focus on a block, `←`/`→` move it by `1 s` (`Shift`: `10 s`) and `Delete`/`Backspace` removes it (one segment always remains). **＋** after the last segment adds a pour that starts `15 s` after the previous pour ends, lasts `10 s`, and holds `60 mL`, shortened when less time or volume remains. A segment with a blank start or a non-positive duration stays on the timeline in error style so it can still be selected and corrected.
- **Recipe limits and dripper removal (注水限制、移開濾杯):** Water temperature `60–100 °C`, `1–10` segments, per-segment duration `≥ 1 s` and volume `≥ 1 mL`, flow rate `≤ 20 mL/s`, non-overlapping segments finishing within `180 s`, and total volume `≤ 500 mL`; a violation is explained beside the field that caused it. **移開濾杯** is a segmented control: **排到停流** (default; no `remove_at`) or **指定時間移開**, which fills in the end of the last pour plus `30 s` (capped at `180 s`) and shows the removal-time field in seconds. The removal time (`remove_at`) must be `1–180 s` and no earlier than the end of the last pour (compared with a `1e-9 s` tolerance for floating-point sums); while it is set, timeline dragging keeps each pour ending by the removal time instead of `180 s`, and a pour typed past it is flagged as an input error but can still be dragged back. The removal time is also a **移開** marker on the timeline: drag it, or focus it and use the arrow keys (`Shift`: `10 s`; `Home`/`End` jump to the last pour's end or `180 s`). With a removal time, the time slider runs continuously up to the curve's final sample, and both plots show a `Remove` line.
- **Automatic runs and retry:** Any valid temperature, pour, or removal-time edit triggers a segmented constant-rate simulation 350 ms after the last edit (`POST /simulate`, or `POST /simulate-psd` when a custom PSD is committed); the page has no run button. Previous plots and values stay visible, dimmed and labeled **上次結果**, until the latest response succeeds; invalid fields pause auto-updates until corrected. When the server or simulation fails, the result card shows the reason and a single **重試** button, which resends the failed request (including a failed PSD apply or revert).
- **Inspecting curves:** Hover or touch either plot, or use the time slider (`0–180 s`), to inspect `Input`, `Cup`, `Retained`, `Slurry`, and `Server` values at the nearest simulated time. Toggle **實測點** during replay to show or hide fitted outflow points and accepted server temperature points, and expand **讀值說明** for reading times and TDS denominators.

### Particle-size analysis: photos and raw CSV (粒徑分析)

Switch to **粒徑分析** (or select the PSD name under **粒徑來源** on **沖煮模擬**). The segmented control **基準｜CSV｜照片** at the top selects the data source: **基準** shows the baseline Kinu 29 4:12 distribution, **CSV** imports a raw particle export, and **照片** analyzes a grind photo.

#### Photo analysis (照片)

Uses the vendored Qt-free, pandas-free core from [coffeegrindsize](../pour_over/coffeegrindsize/NOTICE.md) (`c9035edd`, MIT license). Local PNG or JPEG photos (single-frame, `≤ 16 MB`, `8 × 8 px` minimum, `≤ 25,000,000` decoded pixels) are EXIF-transposed and any transparent alpha or `tRNS` regions are composited over white so transparency is not mistaken for dark grounds.

The preview is also the drop zone: drag a photo onto it or select **選擇照片** (**更換照片** replaces it later). A step bar (**1 比例尺**, **2 範圍**, **3 偵測**, **4 修正與匯出**) opens one step at a time, each with a single primary action; completed steps collapse to a one-line summary (for example `34.3 px/mm` or `全圖`) and can be reopened. The layer toggle (**原圖**, **閾值預覽**, **偵測結果**) and the pan and zoom tools sit above the preview.

1. **Scale (1. 比例尺):** Select **畫參考線**, click two endpoints across an object of known length, and enter **參考長度 (mm)**, or type **比例尺 (px/mm)** directly, then select **下一步**. Pan (**移動**) and zoom (**−**, **＋**, **適合**, **1:1**, mouse wheel) affect display only; all coordinates and lengths stay in original image pixels.
2. **Optional ROI (2. 範圍):** Select **略過** to analyze the full image, or select **圈選 ROI** and click `3–64` polygon vertices (double-click, `Enter`, or **完成圈選** to close; `Backspace` removes the last draft vertex; `Esc` cancels; **清除** resets to full image). Full-image detection is capped at `4,000,000` analysis pixels and `250,000` thresholded pixels; when a large photo exceeds the limit, `/photo/threshold` flags `roi_required` and step 3 offers **圈選 ROI** as its primary action so you can crop to a representative polygon without losing pixel resolution.
3. **Threshold preview and detection (3. 偵測):** Default parameters match upstream `coffeegrindsize` (`threshold = 58.8%`; under **進階偵測參數（預設同原版）**: `min_surface = 5 px²`, `max_cluster_axis = 100 px`, `min_roundness = 0`, `quick = false`). Run **閾值預覽** (`POST /photo/threshold`) to inspect the red mask (**閾值預覽** layer) and workload counts, then run **偵測顆粒** (`POST /photo/detect`) to inspect red outlines and blue centers (**偵測結果** layer). Changing scale, ROI, threshold, or detection parameters clears stale preview or detection outputs.
4. **Erase misdetections, export, or transfer (4. 修正與匯出):** Enable **移除誤判** and adjust **橡皮擦半徑** (`8–60 px`) to exclude false detections (at least one particle must remain; **復原全部移除** restores all). Select **匯出 CSV** to download a standard 7-column `*_PSD_export_data.csv` (`ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE`), or select **轉進粒徑分析** (the step's primary action) to switch to the **CSV** source and analyze the active particles while forwarding the photo run's `min_surface` setting.

#### Raw CSV import (CSV)

The default **基準** source shows the Kinu 29 4:12 raw export (`GET /psd`). Under **CSV**, drag and drop a `PSD_export_data.csv` onto the distribution card or select **選擇檔案** (`POST /psd`); until a file is chosen, the card shows only **選擇 PSD_export_data.csv** and **選擇檔案**. Validation enforces the raw export contract in [Particle-size distribution](model.md#particle-size-distribution) (`PIXEL_SCALE`, `SHORT_AXIS`, `LONG_AXIS`, `SURFACE` required; single positive finite `PIXEL_SCALE`; UTF-8 BOM accepted; `_stats.csv` and zero in-range samples rejected; pseudo-3D `VOLUME` ignored in favor of equivalent-sphere volume). A rejected file is explained in the source row, the button becomes **重新選擇**, and the last valid preview stays. Switching to **基準** previews the baseline PSD again; switching back to **CSV** restores the imported preview.

The 9 unequal-width model bins (`0.075–3.00 mm`, `B1–B9`) are displayed as equal-width categorical bars so wide coarse bins do not create area distortion; empty bins are preserved, **體積占比** and **數量占比** can be toggled, and hovering or clicking bars inspects single-bin counts and shares. Details sit in three collapsed disclosures below the apply row: **分箱明細** (per-bin table; selecting a row also highlights its bar), **計算方式** (all-sample vs model-adopted populations, detection floor, and bin edges), and **套用條件** (when an applied PSD takes effect and the fixed `k` and `τ_tort` limitation).

### Applying a custom PSD, same-recipe comparison, revert, and reset

- **Explicit commit (套用至沖煮):** Uploading a CSV or transferring from **照片** updates only the preview. The apply row below the chart shows a one-line limitation, the active-PSD status (**使用基準** or **已套用 · …**), and **套用至沖煮**, which is hidden on the **基準** source. Brew outputs change only after you select **套用至沖煮** and `POST /simulate-psd` succeeds: while the run is in progress the button reads **套用中…**, after a failure it becomes **重試**, and once the previewed sample is applied it becomes **回到沖煮查看結果**, which switches tabs without rerunning. Invalid recipes, network/HTTP errors, or superseded responses leave the previously committed PSD, **粒徑來源** card, disclosure, comparison, and brew plots unchanged. Editing a photo or its exclusion list invalidates pending photo-derived previews/applies while leaving an already-committed brew sample intact.
- **Same-recipe baseline comparison (同配方基準):** `POST /simulate-psd` evaluates both the custom PSD and the baseline Kinu 29 PSD under the **same water temperature, segmented constant-rate pours, and reading time** (`180 s`, or the same `remove_at`), returning `baseline_comparison`. Each metric card shows the custom value alongside **同配方基準** and `Δ` (omitted values show `—`). Comparing against the same-recipe baseline prevents attributing the replay-to-segmented shift (for Kinu 29, stop time moves from `121.1 s` in second-by-second video replay to `128.3 s` in segmented mode) to particle size.
- **Revert (退回基準粒徑):** When a custom PSD is applied, **退回基準粒徑** appears next to the PSD name under **粒徑來源** on **沖煮模擬**, and **退回基準** appears in the apply row on **粒徑分析**. Restores the baseline Kinu 29 PSD while keeping custom recipe edits (returning directly to exact video replay if the recipe still matches the baseline recipe).
- **Reset (重置基準):** In the top header. Cancels in-flight requests, clears any applied custom PSD, and restores the exact Kinu 29 4:12 video replay, baseline recipe, and measurement overlay.

### Interpreting the outputs and physical limits

- **Two particle populations (all-sample vs model-adopted):** Summary cards on **粒徑分析** report **all-sample** `particle_count`, `d32`, and `Dv50` over all detected particles (`d32_mm`, `dv50_mm`), with **model-adopted** `d32` and `Dv50` (`model_d32_mm`, `model_dv50_mm`) shown as sublabels and carried into the **沖煮模擬** source card and disclosure. Model-adopted values are computed strictly from the 9 in-range bins (`0.075–3.00 mm`) using the same volume-weighted `S/V` and linear bin-interpolation formulas as `V60Params`. Large out-of-range clumps (`≥ 3.00 mm`) can shift all-sample `d32` and `Dv50` sharply while leaving model-adopted values and simulated brews unchanged.
- **Excluded out-of-range volume:** Before applying, **粒徑分析** reports both counts and equivalent-sphere excluded volume fractions below `0.075 mm` (`below_range_volume_fraction`) and at or above `3.00 mm` (`above_range_volume_fraction`). When any particles are `≥ 3.00 mm`, a warning highlights potential clumps excluded by the model so you can inspect or erase them in **照片分析**.
- **Detection floor and missing `min_surface` in raw CSV:** The detection floor is computed as area-equivalent diameter `2·√(A/π) / PIXEL_SCALE`. Transfers from **照片分析** forward the actual `min_surface` (`min_surface_px`) to `/psd` and `/simulate-psd` (`detection_floor_assumed = false`). Because the standard 7-column `PSD_export_data.csv` does not record `min_surface`, direct CSV imports (including re-importing an exported CSV) explicitly apply the default `A = 5 px²` assumption (`detection_floor_assumed = true`) rather than substituting the minimum particle area found in the file. Any bin whose lower edge falls below the floor is marked **偵測下限截斷** (`censored = true`); this indicates optical resolution truncation, not an absence of fines.
- **Reading times and TDS denominators:**
  - *Video replay (`GET /baseline`):* Cup volume, simulated TDS, and EY are read at `125 s` (last `use_for_fit` volume observation); cup temperature is read at `132 s`. Calibration TDS (**校準 TDS**, `11.60 g/L`) divides predicted extracted mass by the **measured** final cup volume (`250.1 mL`), whereas simulated TDS divides cumulative outlet solute mass by predicted cup volume after outflow lag.
  - *Custom runs (`POST /simulate`, `POST /simulate-psd`):* Without a removal time, cup volume, cup temperature, TDS, and EY are all read at `180 s`; if drainage has not stopped by `180 s` (`stop = null`), TDS is omitted because solute at the bed outlet has not finished reaching the cup. With **移開濾杯** (`remove_at`), the simulation ends at the removal time and all four outputs are read there; water still in the dripper (the `Retained` curve at that instant, including outlet hold-up and paper wetting) never reaches the cup and is reported as **濾杯殘留** (`left_in_dripper`). Cup solute is mapped by volume, `M_cup = interp(V_cup(remove_at), V_out, M_extracted)`, so solute in the outlet hold-up leaves with the dripper; TDS `= M_cup / V_cup` and EY `= M_cup / dose` are therefore reported even if the cup was still filling (`stop = null`). A valid cup requires final cup volume `> 2 mL` (`STOP_TOL_ML`) and peak cup outflow `> 0.05 mL/s` (`OBSERVED_STOP_THRESHOLD_MLPS`); below either threshold, stop time, cup temperature, and TDS are omitted (`—`).
- **Fixed `k` and `τ_tort` limitation:** Custom-PSD runs rebuild bin-resolved extraction geometry and recompute `k_beta = k_beta_prior_from_psd()`, but keep Kinu 29's calibrated permeability `k` and slow-pool tortuosity `τ_tort` fixed (along with dose, dripper/server thermal parameters, and `max_EY`). Because permeability is not inferred from PSD alone, custom PSD changes primarily affect extraction (TDS and EY), while flow-rate and stop-time sensitivity to grind size is limited. All custom-PSD scenarios are uncalibrated explorations, not validated cross-grind predictions.

### Reproducible walkthrough and web checks

To verify the end-to-end PSD workflow locally with version-controlled data:

1. Start `uv run v60` and use the page it opens (the address is printed in the terminal). Confirm **沖煮模擬** loads the Kinu 29 4:12 replay (`92 °C`, five pours).
2. Open **粒徑分析**, select **CSV** → **選擇檔案**, and upload [data/kinu_28_light/4:20/PSD_export_data.csv](../data/kinu_28_light/4:20/PSD_export_data.csv). Expected summary: `1,921` total particles (`1,902` in range; `19` below `0.075 mm`, `0.0014%` excluded volume; `0` at or above `3.00 mm`), scale `34.10 px/mm`, all-sample `d32 = 0.912 mm` / `Dv50 = 1.135 mm`, model-adopted `d32 = 0.912 mm` / `Dv50 = 1.126 mm`, and `5 px²` assumed detection floor `73.99 μm`.
3. Keep the default `92 °C` temperature and five-segment pour schedule, then select **套用至沖煮**. Expected `180 s` outputs: cup volume `252.61 mL`, TDS ≈ `13.63 g/L` versus same-recipe baseline Kinu 29 TDS ≈ `11.62 g/L` (`Δ ≈ +2.01 g/L`).
4. Select **退回基準粒徑** next to **粒徑來源** on **沖煮模擬** (or **重置基準** in the header) and confirm the Kinu 29 4:12 baseline state is restored.

Automated regression checks for the local web backend and frontend state machine:

```bash
uv run python -m unittest tests/test_web.py tests/test_web_psd.py tests/test_web_photo.py
node --check pour_over/web_assets/app.js
node --test tests/test_web_ui.cjs tests/test_web_ui_brew.cjs tests/test_web_ui_psd.cjs
```

## Preparing your measurements

Use a separate `data/<case>/` directory for each brew. The [reference case directory](../data/kinu_29_light/4:12/) provides complete examples.

| File | Contents |
|---|---|
| `*_flow_profile.csv` or `*_flow_profile_video.csv` | Time-series readings with recipe metadata repeated on every row |
| `*_psd_bins.csv` | Model-ready PSD converted from raw particle exports |
| `*_psd_summary.csv` | PSD summaries and measurement-scale diagnostics |

Main flow-profile columns are `time_s`, `poured_weight_g`, `drained_volume_ml`, and `use_for_fit`. Metadata includes `dose_g`, `bed_height_cm`, `brew_temp_C`, `ambient_temp_C`, `dripper_mass_g`, and `final_tds_pct`. Use the complete example CSV and the loading rules in [measured_io.py](../pour_over/measured_io.py) as the contract; this list is not a minimal schema.

Video profiles take precedence when available. Hand-logged outflow readings may be biased; cases without video retain the `drained_log_bias_suspected` quality flag. Frame readings, temperature observations, and profile construction are documented in the [video workflow](../tools/video/README.md).

PSD input comes from raw exports of the [coffeegrindsize fork](https://github.com/latteine1217/coffeegrindsize). Inspect conversion options with:

```bash
uv run python -m pour_over.psd --help
```

See [Particle-size distribution](model.md#particle-size-distribution) for field and scale definitions. `PIXEL_SCALE` is in px/mm. Missing or inconsistent scale metadata must be resolved at the source; do not guess units or rescale using `D10`.

## Calibration workflow

1. **Preprocessing:** Load through `_prepare_measured_case(preprocess=True)`. Pour-rate reconstruction, running-max corrections, and reading-time uncertainty propagation are applied in memory. Raw CSVs remain unchanged.
2. **Hydraulics:** Fit `k`, Corey-type `n`, and `τ_wet`. Stages 1/2/4 minimize only `chi2_hydraulic` to avoid absorbing errors from uncalibrated thermal and extraction parameters.
3. **Heat transfer:** Fit `U` for cases with an accepted video temperature series, or server cooling for cases with only one cup temperature. Stage 5 uses total χ².
4. **Extraction:** After hydraulics converges, constrain `τ_tort` with final TDS. Stage 7 uses total χ². The comparison divides dissolved mass by measured final beverage volume, taken from the last `use_for_fit` row before dripper removal.

Fitting uses bounded least squares with two LHS starts and a sibling warm-start. `k_beta` is fixed to the PSD-derived value, outlet lag to `0.5 s`, and `max_EY` to its roast prior. ODE integration is piecewise, with tolerances no looser than `rtol=1e-7` and `atol=1e-9`.

### Generating fit artifacts for your case

After preparing the data, replace these paths with your own:

```python
from pour_over.fitting import generate_measured_flow_fit_artifacts

params, info = generate_measured_flow_fit_artifacts(
    csv_path="data/my_brew/my_brew_flow_profile.csv",
    plot_path="data/my_brew/my_brew_flow_fit.png",
    summary_path="data/my_brew/my_brew_flow_fit_summary.csv",
)
```

Outputs include a summary CSV, measured-versus-model comparison, residual time series, and retention comparison. Video temperature readings also produce a thermal video check. The summary contains parameters, available conditional confidence intervals, χ² components, quality flags, and `preprocess_corrections`. An unavailable interval does not mean that a parameter is precisely determined.

Inspect `profile_source`, `profile_path`, `fit_live_param_names`, active parameter bounds, and `preprocess_corrections`. The reference case currently has only `t=0s reading_time_sigma_s 1->0.1 (video frame-resolved readings)`. Unexpected corrections require checking the data and code.

## Calibration report and diagnostics

The overview presents measured and model values side by side for the reference brew. Values come from the [kinu29/4:12 summary](../data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_summary.csv). This section supplies field definitions, statistical checks, and diagnostic links.

| Overview item | Summary fields | Comparison conditions |
|---|---|---|
| Outflow stop time | `stop_flow_time_s` / `cup_stop_time_s` | Both use the liquid-level stop operator; this is not dripper removal time |
| Final cup temperature | `final_cup_temp_C` / `mixed_cup_temp_C` | Evaluated at `final_temp_read_time_s = 132 s`; with an accepted temperature series, the single reading is diagnostic, is not counted again in χ², and is not an independent held-out observation |
| TDS | `final_tds_gl_obs` / `tds_pred_measured_denominator` | Model dissolved mass divided by measured final volume; one concentration observation fits one `τ_tort` per case |
| Outflow curve RMSE | `rmse_ml` | Root mean square of volume residuals within the fit mask, not a maximum error or uncertainty bound |
| Server temperature RMSE | `server_series_rmse_C` | Accepted fitted readings: 6 points with at least 150 mL for the reference case; not the full-series diagnostic `thermal_video_server_rmse_C` |

The 2–4 s second-pour lead comes from the [current baseline's timing diagnostics](experiment_log.md#baseline-current), not a conversion of RMSE. The overview rounds values for readability; CSVs retain full precision. Differences are calculated as model minus measured values before rounding.

### Four-case checks

Results below come from the current [benchmark CSV](../data/benchmark_suite_summary.csv). The reference closure parameters are transferred to the other cases, keeping each case's measured inputs and PSD. Reduced χ² measures overall mismatch normalized by measurement uncertainty. It must be interpreted alongside residual temporal correlation and the other gates; a small value does not establish correctness at every time or for every mechanism.

| Case | Data source | Reduced χ² | Result and failing checks |
|---|---|---:|---|
| Kinu 29 · 4/12 (reference) | Video | 0.375 | PASS |
| Kinu 27 · 4/12 | Video | 2.815 | FAIL: retention, cup temperature, and TDS |
| Kinu 28 · 4/20 | Video | 3.580 | FAIL: reduced χ², residual temporal correlation, and retention |
| Kinu 29 · 4/11 | Hand log | 11.403 | FAIL: reduced χ², residual temporal correlation, and TDS; suspected outflow-reading bias |

### Reference diagnostic figures

| Figure | Purpose |
|---|---|
| [Measured versus model](../data/kinu_29_light/4:12/kinu29_light_20g_flow_fit.png) | Compare cumulative outflow, interval flow rates, and residuals to locate local discrepancies such as pour restart |
| [Residual time series](../data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_residuals.png) | Inspect systematic temporal structure in the residuals |
| [Water retention](../data/kinu_29_light/4:12/kinu29_light_20g_flow_fit_retention.png) | Compare bed water retention over time |
| [Video temperature diagnostics](../data/kinu_29_light/4:12/kinu29_light_20g_thermal_video_check.png) | Compare temperatures using the summary's QC, masks, and time-series error fields |

## Benchmark and identifiability

```bash
uv run python -m pour_over benchmark --all-cases
```

The CLI refits the **reference case**, evaluates gates by transferring its calibrated closure parameters to the other cases, then runs local reference-case identifiability analysis. `--all-cases` expands benchmark evaluation; it does not refit every case. This command updates reference artifacts, the benchmark CSV, and identifiability outputs.

Each benchmark run also writes a unified execution report:

- `data/reports/latest_benchmark_run.json` — machine-readable run metadata, stage runtimes,
  solver settings, case gate results, identifiability summary, artifact paths, and freshness checks;
- `data/reports/latest_benchmark_run.md` — the same information in a compact human-readable report.

The report uses one primary case (`kinu29/4:12`) for calibration and full diagnostic figures.
The other cases are transfer/evaluation cases: the primary closure parameters are applied to them,
while their measured inputs and PSD remain local. Their metrics and gate results are shown in the
report, but their case-specific figures are not mixed into the primary calibration narrative.
This is not held-out prediction validation. Existing case CSV/PNG/summary artifacts remain the
detailed sources.

The execution modes are explicit:

```bash
# Refit the canonical case, then evaluate the benchmark and identifiability.
uv run python -m pour_over benchmark

# Reuse the primary calibrated summary; never refit implicitly.
uv run python -m pour_over evaluate --all-cases

# Refit only the canonical calibration artifacts.
uv run python -m pour_over calibrate
```

`evaluate` fails if a required calibrated summary is missing instead of silently fitting it.
This keeps calibration and evaluation separate when new measurements are added later.

| Gate | Threshold |
|---|---|
| Reduced χ² | ≤ 3.0 |
| Final retention relative error | ≤ 15%, when the observation is positive |
| Standardized residual temporal correlation | Durbin–Watson ≥ 1.0 **or** lag-1 ≤ 0.5 |
| Absolute cup temperature error | ≤ 1.0 °C |
| Accepted server temperature series RMSE | ≤ 2.0 °C |
| Absolute TDS error | ≤ 1.44 g/L |
| Water balance residual | ≤ 0.05 mL |
| Clipping activity fraction | ≤ 1% |

Interpret missing accepted observations using applicability and QC fields. An unevaluated item is not an independent validation pass. CLI completion does not imply successful research validation: inspect individual checks in the [benchmark CSV](../data/benchmark_suite_summary.csv). In the current transfer evaluation, only the reference case passes and all three transfer cases fail; the full suite does not pass.

Confidence intervals are conditional slices with other parameters fixed, not full joint intervals. If neither bound is identifiable within a ±2× range, freeze the parameter rather than adding fitting freedom.

New fits, scans, or benchmarks that produce research conclusions require updating the [experiment log](experiment_log.md) and its index under the project protocol. Documentation-only editing does not create a new experiment record.

## Code and data organization

| Location | Responsibility |
|---|---|
| [core.py](../pour_over/core.py), [params.py](../pour_over/params.py), [constant.py](../pour_over/constant.py) | Coupled ODEs, closures, recipes, and physical constants |
| [psd.py](../pour_over/psd.py) | Raw particle measurements to model-ready bins |
| [measured_io.py](../pour_over/measured_io.py), [preprocess.py](../pour_over/preprocess.py) | Measurement loading, fixed observation constants, and auditable preprocessing |
| [observation.py](../pour_over/observation.py) | Outlet lag, server observations, and stop operators |
| [calibrated_state.py](../pour_over/calibrated_state.py) | Shared canonical-case selection and summary restoration, including frozen priors and actual fitted parameter names |
| [fit_config.py](../pour_over/fit_config.py) | Shared measurement uncertainties, solver presets, priors, and calibration search settings |
| [evaluation.py](../pour_over/evaluation.py) | Prepared measured cases, the shared χ² calculation, diagnostics, and provenance |
| [fitting.py](../pour_over/fitting.py), [benchmark.py](../pour_over/benchmark.py), [identifiability.py](../pour_over/identifiability.py) | Staged calibration, gates, and parameter identifiability |
| [showcase_state.py](../pour_over/showcase_state.py), [viz.py](../pour_over/viz.py), [analysis.py](../pour_over/analysis.py) | Scenarios around the shared calibration baseline, figures, sensitivity, and grind analysis |
| [web.py](../pour_over/web.py), [web_psd.py](../pour_over/web_psd.py), [web_photo.py](../pour_over/web_photo.py), [web_assets/](../pour_over/web_assets/), [coffeegrindsize/](../pour_over/coffeegrindsize/NOTICE.md) | Local V60 web server, stateless PSD CSV / photo analysis endpoints, UI assets, and vendored Qt-free detection core |
| [data/](../data/), [tools/video/](../tools/video/README.md), [tests/](../tests/) | Measurements and calibration artifacts, video workflow, and regression tests |

Measurement evaluation and plotting share settings through `fit_config`; they do not import the optimizer. Both benchmark replay and showcase scenarios restore summaries through `calibrated_state`, preserving their existing missing-file and legacy-summary behavior. Existing imports from `fitting` remain compatible through re-exports; the package-level exports still load eagerly.

Raw videos and photographs are not version-controlled. Frame readings and derived data are retained under `data/<case>/video/`.

Version control retains source code, tests, dependency locks, measurement data, calibration artifacts, literature evidence, and the experiment log. Agent execution plans under `docs/superpowers/`, tool caches, and local media stay outside version control. Project instructions in `AGENTS.md` and its import files remain part of the repository; they define the maintenance protocol rather than recording agent sessions.
