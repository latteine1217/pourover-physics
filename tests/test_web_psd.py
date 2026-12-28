import csv
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import numpy as np

from pour_over import PourProtocol, simulate_brew, web
from pour_over.calibrated_state import (
    CANONICAL_FLOW_CSV_NAME, canonical_case_dir, load_calibrated_state, summary_path_for,
)
from pour_over.evaluation import prepare_measured_case
from pour_over.fit_config import SOLVER_FINE
from pour_over.measured_io import MEASURED_VESSEL_EQUIV_ML
from pour_over.observation import apply_outflow_lag, model_level_stop_time
from pour_over.psd import (
    DEFAULT_BIN_EDGES_MM,
    infer_psd_bins,
    infer_psd_summary,
    psd_overrides_for_model,
    save_psd_bins_csv,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
KINU29_RAW = PROJECT_ROOT / "data/kinu_29_light/4:12/PSD_export_data.csv"
KINU29_BINS = PROJECT_ROOT / "data/kinu_29_light/4:12/kinu29_psd_bins.csv"
KINU29_STATS = PROJECT_ROOT / "data/kinu_29_light/4:12/PSD_export_data_stats.csv"
KINU28_RAW = PROJECT_ROOT / "data/kinu_28_light/4:20/PSD_export_data.csv"
KINU28_BINS = PROJECT_ROOT / "data/kinu_28_light/4:20/kinu28_psd_bins.csv"
KINU29_LEGACY_RAW = PROJECT_ROOT / "data/kinu_29_light/kinu29_PSD_export_data.csv"
CUSTOM = {"temperature": 88, "pours": [[0, 60, 10], [45, 240, 35]]}


def _read_bins_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return [{k: float(v) for k, v in row.items()} for row in csv.DictReader(handle)]


def _tamper_volume_column(csv_text: str) -> str:
    """改寫原始 VOLUME 欄，驗證模型與分析皆採等效球體而非偽 3D 體積。"""
    lines = csv_text.splitlines()
    rows = list(csv.DictReader(lines))
    fieldnames = list(rows[0].keys())
    out = [",".join(fieldnames)]
    for idx, row in enumerate(rows):
        row = dict(row)
        row["VOLUME"] = str(1e9 if idx == 0 else 0.001)
        out.append(",".join(row[name] for name in fieldnames))
    return "\n".join(out) + "\n"


class WebPsdTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = canonical_case_dir() / CANONICAL_FLOW_CSV_NAME
        cls.state = load_calibrated_state(cls.path, summary_path_for(cls.path))
        cls.case = prepare_measured_case(cls.path, preprocess=True)
        cls.server = web.make_server(0)
        cls.thread = threading.Thread(target=cls.server.serve_forever)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def request(self, path, body=None, status=200, **headers):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=15)
        self.addCleanup(conn.close)
        if body is not None:
            headers.setdefault("Content-Type", "application/json")
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        self.assertEqual(response.status, status)
        data = response.read()
        return json.loads(data) if response.getheader("Content-Type", "").startswith("application/json") else data

    def _assert_matches_bins_csv(self, payload: dict, bins_csv_path: Path):
        expected_rows = {int(r["bin_index"]): r for r in _read_bins_csv(bins_csv_path)}
        self.assertEqual(payload["bin_edges_mm"], list(DEFAULT_BIN_EDGES_MM))
        self.assertEqual(len(payload["bins"]), len(DEFAULT_BIN_EDGES_MM) - 1)
        for idx, item in enumerate(payload["bins"]):
            self.assertEqual(item["bin_index"], idx)
            self.assertEqual(item["d_lo_mm"], DEFAULT_BIN_EDGES_MM[idx])
            self.assertEqual(item["d_hi_mm"], DEFAULT_BIN_EDGES_MM[idx + 1])
            self.assertEqual(item["censored"], item["d_lo_mm"] < payload["detection_floor_mm"])
            if idx in expected_rows:
                ref = expected_rows[idx]
                self.assertEqual(item["particle_count"], int(ref["particle_count"]))
                self.assertAlmostEqual(item["num_fraction"], ref["num_fraction"], places=15)
                self.assertAlmostEqual(item["volume_fraction"], ref["volume_fraction"], places=15)
            else:
                self.assertEqual(item["particle_count"], 0)
                self.assertEqual(item["num_fraction"], 0.0)
                self.assertEqual(item["volume_fraction"], 0.0)

    def test_get_psd_matches_kinu29_412_reference(self):
        payload = self.request("/psd")
        self.assertTrue(payload["is_baseline"])
        self.assertEqual(payload["particle_count"], 1941)
        self.assertEqual(payload["in_range_count"], 1922)
        self.assertEqual(payload["below_range_count"], 19)
        self.assertEqual(payload["above_range_count"], 0)
        self.assertAlmostEqual(payload["d32_mm"], 1.069015517047765, places=15)
        self.assertAlmostEqual(payload["dv50_mm"], 1.3368195473225704, places=15)
        self.assertAlmostEqual(payload["pixel_scale_px_per_mm"], 34.2658, places=12)
        self._assert_matches_bins_csv(payload, KINU29_BINS)

    def test_post_psd_matches_kinu29_kinu28_and_preserves_empty_censored_bins(self):
        raw29 = KINU29_RAW.read_text(encoding="utf-8")
        res29 = self.request("/psd", json.dumps({"csv": raw29, "filename": "dir/../PSD_export_data.csv"}))
        self.assertFalse(res29["is_baseline"])
        self.assertEqual(res29["source"], "PSD_export_data.csv")
        self.assertEqual(res29["particle_count"], 1941)
        self.assertEqual(res29["in_range_count"], 1922)
        self.assertEqual(res29["below_range_count"], 19)
        self.assertEqual(res29["above_range_count"], 0)
        self.assertAlmostEqual(res29["d32_mm"], 1.069015517047765, places=15)
        self.assertAlmostEqual(res29["dv50_mm"], 1.3368195473225704, places=15)
        self._assert_matches_bins_csv(res29, KINU29_BINS)

        # UTF-8 BOM 與竄改偽 3D VOLUME 欄都不得影響結果。
        bom_tampered = "\ufeff" + _tamper_volume_column(raw29)
        res29_tampered = self.request("/psd", json.dumps({"csv": bom_tampered}))
        self.assertAlmostEqual(res29_tampered["d32_mm"], res29["d32_mm"], places=15)
        self.assertAlmostEqual(res29_tampered["dv50_mm"], res29["dv50_mm"], places=15)
        self.assertEqual(res29_tampered["bins"], res29["bins"])

        # Kinu 28 4:20
        raw28 = KINU28_RAW.read_text(encoding="utf-8")
        res28 = self.request("/psd", json.dumps({"csv": raw28, "filename": "kinu28.csv"}))
        self.assertEqual(res28["particle_count"], 1921)
        self.assertEqual(res28["in_range_count"], 1902)
        self.assertEqual(res28["below_range_count"], 19)
        self.assertEqual(res28["above_range_count"], 0)
        self.assertAlmostEqual(res28["d32_mm"], 0.9120531043601184, places=15)
        self._assert_matches_bins_csv(res28, KINU28_BINS)

        # 低倍率掃描：第 0 桶為空桶且被偵測下限截斷，第 1 桶亦被截斷。
        raw_legacy = KINU29_LEGACY_RAW.read_text(encoding="utf-8")
        res_legacy = self.request("/psd", json.dumps({"csv": raw_legacy, "filename": "legacy.csv"}))
        self.assertEqual(len(res_legacy["bins"]), len(DEFAULT_BIN_EDGES_MM) - 1)
        self.assertEqual(res_legacy["bins"][0]["particle_count"], 0)
        self.assertEqual(res_legacy["bins"][0]["num_fraction"], 0.0)
        self.assertEqual(res_legacy["bins"][0]["volume_fraction"], 0.0)
        self.assertTrue(res_legacy["bins"][0]["censored"])
        self.assertTrue(res_legacy["bins"][1]["censored"])
        self.assertFalse(res_legacy["bins"][2]["censored"])

    def test_simulate_psd_changes_simulation_and_matches_direct_model(self):
        baseline_before = self.request("/baseline")
        base_custom = self.request("/simulate", json.dumps(CUSTOM))

        raw29 = KINU29_RAW.read_text(encoding="utf-8")
        sim29 = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": raw29}))
        self.assertAlmostEqual(sim29["volume"], base_custom["volume"], places=12)
        self.assertAlmostEqual(sim29["cup_temp"], base_custom["cup_temp"], places=12)
        self.assertAlmostEqual(sim29["ey"], base_custom["ey"], places=12)
        self.assertAlmostEqual(sim29["tds"], base_custom["tds"], places=12)
        self.assertAlmostEqual(sim29["stop"], base_custom["stop"], places=12)

        raw28 = KINU28_RAW.read_text(encoding="utf-8")
        sim28 = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": raw28}))
        self.assertNotIn("measured", sim28)
        self.assertNotIn("calibrated_tds", sim28)
        self.assertEqual(sim28["volume_time"], 180)
        self.assertEqual(sim28["temp_time"], 180)
        # 28/4:20 必須明確改變模擬結果。
        self.assertNotAlmostEqual(sim28["ey"], base_custom["ey"], places=2)
        self.assertNotAlmostEqual(sim28["tds"], base_custom["tds"], places=2)

        # 直接依現有 PSD 管線與 V60Params 重建並逐項比對。
        with tempfile.TemporaryDirectory() as tmp:
            raw_path = Path(tmp) / "raw.csv"
            bins_path = Path(tmp) / "bins.csv"
            raw_path.write_text(raw28, encoding="utf-8")
            summary = infer_psd_summary(raw_path)
            bins = infer_psd_bins(raw_path)
            save_psd_bins_csv(bins_path, bins)
            overrides = psd_overrides_for_model(summary, bins_path)
            probe = replace(self.state.params, T_brew=CUSTOM["temperature"] + 273.15, **overrides)
            params = replace(probe, k_beta=probe.k_beta_prior_from_psd())
            self.assertEqual(params.k, self.state.params.k)
            self.assertEqual(params.tau_tort, self.state.params.tau_tort)
            self.assertAlmostEqual(params.k_beta, 2289.7292716366032, places=12)
            self.assertAlmostEqual(params.k_beta, probe.k_beta_prior_psd, places=12)
            self.assertNotAlmostEqual(params.k_beta, self.state.params.k_beta, places=1)
            protocol = PourProtocol(pours=CUSTOM["pours"])
            sim = simulate_brew(params, protocol, t_end=180, **SOLVER_FINE)
            layer = apply_outflow_lag(
                sim, self.state.tau_lag_s, ambient_temp_C=self.case["ambient_temp_C"],
                vessel_equivalent_ml=MEASURED_VESSEL_EQUIV_ML,
                lambda_server_ambient=params.lambda_server_ambient,
            )
            expected_stop = model_level_stop_time(
                layer, sim["t"], np.arange(181), np.ones(181, bool), protocol.last_pour_end(),
            )
            self.assertEqual(sim28["volume"], layer["v_cup_ml"][-1])
            self.assertEqual(sim28["cup_temp"], layer["T_server_C"][-1])
            self.assertEqual(sim28["ey"], sim["EY_pct"][-1])
            self.assertAlmostEqual(sim28["tds"], 1000 * sim["M_extracted_g"][-1] / sim28["volume"], places=12)
            self.assertEqual(sim28["stop"], expected_stop)

        # 92°C 五段預設近似套用 Kinu 28 4:20 驗收基準值。
        default_recipe = {
            "temperature": baseline_before["temperature"],
            "pours": baseline_before["pours"],
            "csv": raw28,
        }
        sim28_default = self.request("/simulate-psd", json.dumps(default_recipe))
        self.assertAlmostEqual(sim28_default["volume"], 252.6148887739859, places=9)
        self.assertAlmostEqual(sim28_default["tds"], 13.627563671701004, places=9)

        # 改寫原始 VOLUME 欄不得改變模擬結果。
        sim28_tampered = self.request(
            "/simulate-psd", json.dumps({**CUSTOM, "csv": _tamper_volume_column(raw28)}),
        )
        self.assertEqual(sim28_tampered["ey"], sim28["ey"])
        self.assertEqual(sim28_tampered["tds"], sim28["tds"])
        self.assertEqual(sim28_tampered["volume"], sim28["volume"])

        # 既有基準與原 /simulate 不得受污染。
        self.assertEqual(self.request("/baseline"), baseline_before)
        self.assertEqual(self.request("/simulate", json.dumps(CUSTOM)), base_custom)

    def test_invalid_psd_inputs_rejected(self):
        stats_csv = KINU29_STATS.read_text(encoding="utf-8")
        header = "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE\n"
        bad_csvs = [
            "",
            "   \n",
            stats_csv,
            header,
            "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME\n0,100,0.5,4,8,400\n",
            "ID,SURFACE,PIXEL_SCALE\n0,100,34.0\n",
            header + "0,100,0.5,4,8,400,0\n",
            header + "0,100,0.5,4,8,400,-34.0\n",
            header + "0,100,0.5,4,8,400,nan\n",
            header + "0,100,0.5,4,8,400,inf\n",
            header + "0,100,0.5,4,8,400,34.0\n1,100,0.5,4,8,400,35.0\n",
            header + "0,100,0.5,-4,8,400,34.0\n",
            header + "0,100,0.5,-4,-8,400,34.0\n",
            header + "0,100,0.5,0,8,400,34.0\n",
            header + "0,0,0.5,4,8,400,34.0\n",
            header + "0,-10,0.5,4,8,400,34.0\n",
            header + "0,100,0.5,nan,8,400,34.0\n",
            header + "0,100,0.5,4,inf,400,34.0\n",
            header + "0,100,0.5,abc,8,400,34.0\n",
            header + "0,100,0.5,4,8\n",
            header + "0,100,0.5,4,8,400,34.0,extra\n",
            header + "0,5,1.0,0.5,0.5,1,34.0\n",        # 全部低於 0.075 mm
            header + "0,50000,1.0,100,100,1000,34.0\n", # 全部 >= 3.00 mm
            header + "0,100,0.5,4,8,400,34.0\x00\n",
            # strict CSV 引號錯誤、過長欄位（csv.Error）、無效 ROUNDNESS / VOLUME。
            header + '"0"x,100,0.5,4,8,400,34.0\n',
            header + "0,100,nan,4,8,400,34.0\n",
            header + "0,100,-0.5,4,8,400,34.0\n",
            header + "0,100,0.5,4,8,-1,34.0\n",
            header + "0,100,0.5,4,8,inf,34.0\n",
            header + ("0" * (csv.field_size_limit() + 1)) + ",100,0.5,4,8,400,34.0\n",
        ]
        for idx, bad_csv in enumerate(bad_csvs):
            with self.subTest(case=idx):
                err = self.request("/psd", json.dumps({"csv": bad_csv}), status=400)
                self.assertIn("error", err)
                self.assertNotIn("v60_psd_", err["error"])
                err2 = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": bad_csv}), status=400)
                self.assertIn("error", err2)
                self.assertNotIn("v60_sim_psd_", err2["error"])

        # 過長欄位等錯誤後，同一伺服器後續合法請求必須正常重試成功。
        raw29 = KINU29_RAW.read_text(encoding="utf-8")
        retry_psd = self.request("/psd", json.dumps({"csv": raw29}))
        self.assertEqual(retry_psd["particle_count"], 1941)
        retry_sim = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": raw29}))
        self.assertTrue(retry_sim["valid_cup"])

    def test_psd_http_limits_and_security(self):
        # 既有 /simulate 大小上限不得擴大。
        self.request("/simulate", " " * (web.MAX_BODY + 1), 413)
        # /psd 與 /simulate-psd 超過專屬上限應在讀 body 前直接回 413。
        for path in ("/psd", "/simulate-psd"):
            with self.subTest(oversized=path):
                with closing(http.client.HTTPConnection(*self.server.server_address, timeout=5)) as conn:
                    conn.putrequest("POST", path)
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("Content-Length", str(web.MAX_PSD_BODY + 1))
                    conn.endheaders()
                    response = conn.getresponse()
                    self.assertEqual(response.status, 413)
                    self.assertIn("error", json.loads(response.read()))
        # Content-Type、Host、Origin、未知欄位檢查。
        self.request("/psd", "{}", 415, **{"Content-Type": "text/csv"})
        self.request("/simulate-psd", "{}", 415, **{"Content-Type": "text/plain"})
        self.request("/psd", "{}", 403, Origin="https://example.org")
        self.request("/psd", status=403, Host="example.org")
        self.request("/simulate-psd", "{}", 403, Origin="https://example.org")
        self.request("/psd", json.dumps({"csv": "a", "path": "/etc/passwd"}), 400)
        self.request("/psd", json.dumps({"csv": 123}), 400)
        self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": KINU29_RAW.read_text(encoding="utf-8"), "extra": 1}), 400)
        self.request("/simulate-psd", json.dumps({"temperature": 120, "pours": CUSTOM["pours"], "csv": KINU29_RAW.read_text(encoding="utf-8")}), 400)
        # 併發名額受共用 BoundedSemaphore 保護。
        for _ in range(4):
            self.assertTrue(self.server.slots.acquire(blocking=False))
            self.addCleanup(self.server.slots.release)
        self.assertIn("error", self.request("/psd", json.dumps({"csv": KINU29_RAW.read_text(encoding="utf-8")}), 503))
        self.assertIn("error", self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": KINU29_RAW.read_text(encoding="utf-8")}), 503))
        self.assertTrue(self.request("/psd"))

    def test_synthetic_4mm_clumps_model_scales_and_out_of_range_volume_fraction(self):
        # 在 Kinu 29 基準 CSV 加 20 顆直徑 4 mm 合成圓粒，驗證全樣本與模型採用值、排除體積占比與模擬一致。
        raw29 = KINU29_RAW.read_text(encoding="utf-8")
        scale = 34.2658
        radius_px = 2.0 * scale
        surface_px2 = float(np.pi * radius_px * radius_px)
        extra_rows = [
            f"{10000 + i},{surface_px2},1.0,{radius_px},{radius_px},{surface_px2 * radius_px},{scale}"
            for i in range(20)
        ]
        clumped_csv = raw29.rstrip() + "\n" + "\n".join(extra_rows) + "\n"

        base_psd = self.request("/psd")
        clumped_psd = self.request("/psd", json.dumps({"csv": clumped_csv, "filename": "clumps_4mm.csv"}))

        self.assertEqual(clumped_psd["particle_count"], 1961)
        self.assertEqual(clumped_psd["in_range_count"], 1922)
        self.assertEqual(clumped_psd["below_range_count"], 19)
        self.assertEqual(clumped_psd["above_range_count"], 20)
        self.assertAlmostEqual(clumped_psd["d32_mm"], 1.979794508246, places=9)
        self.assertAlmostEqual(clumped_psd["dv50_mm"], 4.0, places=12)
        self.assertAlmostEqual(clumped_psd["above_range_volume_fraction"] * 100.0, 62.782609, places=5)
        self.assertGreater(clumped_psd["below_range_volume_fraction"], 0.0)
        self.assertAlmostEqual(
            clumped_psd["out_of_range_volume_fraction"],
            clumped_psd["below_range_volume_fraction"] + clumped_psd["above_range_volume_fraction"],
            places=15,
        )
        # 模型採用的 d32 / Dv50 必須與 V60Params 完全一致，且與基準相同。
        self.assertAlmostEqual(clumped_psd["model_d32_mm"], 1.06916000512, places=9)
        self.assertAlmostEqual(clumped_psd["model_dv50_mm"], 1.34814516983, places=9)
        self.assertAlmostEqual(base_psd["model_d32_mm"], self.state.params.d32 * 1e3, places=15)
        self.assertAlmostEqual(base_psd["model_dv50_mm"], self.state.params.Dv50 * 1e3, places=15)
        self.assertEqual(clumped_psd["model_d32_mm"], base_psd["model_d32_mm"])
        self.assertEqual(clumped_psd["model_dv50_mm"], base_psd["model_dv50_mm"])
        self.assertEqual(clumped_psd["bins"], base_psd["bins"])

        # 套用含 4 mm 團塊的 CSV 與套用原基準 CSV 的模擬曲線與指標須完全相同。
        baseline = self.request("/baseline")
        recipe = {"temperature": baseline["temperature"], "pours": baseline["pours"]}
        sim_base = self.request("/simulate", json.dumps(recipe))
        sim_clumped = self.request("/simulate-psd", json.dumps({**recipe, "csv": clumped_csv}))
        self.assertEqual(sim_clumped["curve"], sim_base["curve"])
        for key in ("stop", "volume", "cup_temp", "tds", "ey"):
            self.assertEqual(sim_clumped[key], sim_base[key])
            self.assertEqual(sim_clumped["baseline_comparison"][key], sim_base[key])

    def test_same_recipe_baseline_comparison_and_replay_difference_attribution(self):
        baseline = self.request("/baseline")
        recipe = {"temperature": baseline["temperature"], "pours": baseline["pours"]}
        seg_base = self.request("/simulate", json.dumps(recipe))
        raw29 = KINU29_RAW.read_text(encoding="utf-8")
        sim_psd29 = self.request("/simulate-psd", json.dumps({**recipe, "csv": raw29}))

        # 重播停流 121.13 s 與分段停流 128.33 s 不同，但同配方比較必須逐項一致（差異為 0）。
        self.assertAlmostEqual(baseline["stop"], 121.13, places=2)
        self.assertAlmostEqual(seg_base["stop"], 128.33, places=2)
        self.assertEqual(sim_psd29["volume_time"], 180)
        self.assertEqual(sim_psd29["temp_time"], 180)
        comp = sim_psd29["baseline_comparison"]
        self.assertEqual(comp["volume_time"], 180)
        self.assertEqual(comp["temp_time"], 180)
        self.assertEqual(comp["valid_cup"], seg_base["valid_cup"])
        for key in ("stop", "volume", "cup_temp", "tds", "ey"):
            self.assertEqual(comp[key], seg_base[key])
            self.assertEqual(sim_psd29[key], comp[key])

        # 更換配方（CUSTOM）與 Kinu 28 時，baseline_comparison 須同步對應 CUSTOM 配方。
        seg_custom = self.request("/simulate", json.dumps(CUSTOM))
        raw28 = KINU28_RAW.read_text(encoding="utf-8")
        sim_psd28 = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": raw28}))
        for key in ("stop", "volume", "cup_temp", "tds", "ey"):
            self.assertEqual(sim_psd28["baseline_comparison"][key], seg_custom[key])
        self.assertNotAlmostEqual(sim_psd28["tds"], sim_psd28["baseline_comparison"]["tds"], places=2)

    def test_simulate_psd_remove_dripper_uses_same_read_time(self):
        body = {**CUSTOM, "remove_at": 90}
        seg = self.request("/simulate", json.dumps(body))
        raw28 = KINU28_RAW.read_text(encoding="utf-8")
        sim28 = self.request("/simulate-psd", json.dumps({**body, "csv": raw28}))
        self.assertEqual(sim28["remove_at"], 90)
        self.assertEqual((sim28["volume_time"], sim28["temp_time"]), (90, 90))
        self.assertEqual(sim28["curve"]["time"][-1], 90)
        self.assertGreater(sim28["left_in_dripper"], 0)
        comp = sim28["baseline_comparison"]
        self.assertEqual((comp["volume_time"], comp["temp_time"]), (90, 90))
        for key in ("stop", "volume", "cup_temp", "tds", "ey"):
            self.assertEqual(comp[key], seg[key])
        self.request("/simulate-psd", json.dumps({**CUSTOM, "remove_at": 79, "csv": raw28}), status=400)
        # 浮點邊界：0.1 + 1.1 的注水結束與 1.2 s 移開視為相等。
        edge = {"temperature": 92, "pours": [[0.1, 10, 1.1]], "csv": raw28}
        sim_edge = self.request("/simulate-psd", json.dumps({**edge, "remove_at": 1.2}))
        self.assertEqual(sim_edge["baseline_comparison"]["volume_time"], 1.2)
        self.request("/simulate-psd", json.dumps({**edge, "remove_at": 1.1999}), status=400)

    def test_min_surface_floor_override_default_assumption_and_validation(self):
        # 100 px/mm 下：min_surface = 100 px² -> 下限 112.84 μm（B1 截斷、B2 正常）；
        # 未提供 min_surface -> 預設假設 5 px² -> 下限 25.23 μm（不以樣本最小值 200 px² 代替）。
        csv_100 = (
            "ID,SURFACE,ROUNDNESS,SHORT_AXIS,LONG_AXIS,VOLUME,PIXEL_SCALE\n"
            "0,200,1.0,7.9788456,7.9788456,1595.769,100.0\n"
            "1,8000,1.0,50.46265,50.46265,403701.2,100.0\n"
        )
        default_psd = self.request("/psd", json.dumps({"csv": csv_100, "filename": "direct.csv"}))
        self.assertTrue(default_psd["detection_floor_assumed"])
        self.assertAlmostEqual(default_psd["detection_floor_surface_px"], 5.0, places=12)
        self.assertAlmostEqual(default_psd["detection_floor_mm"] * 1000.0, 25.2313252202, places=2)
        self.assertFalse(default_psd["bins"][0]["censored"])
        self.assertFalse(default_psd["bins"][1]["censored"])

        photo_psd = self.request("/psd", json.dumps({"csv": csv_100, "filename": "photo.csv", "min_surface": 100}))
        self.assertFalse(photo_psd["detection_floor_assumed"])
        self.assertAlmostEqual(photo_psd["detection_floor_surface_px"], 100.0, places=12)
        self.assertAlmostEqual(photo_psd["detection_floor_mm"] * 1000.0, 112.8379167096, places=2)
        self.assertTrue(photo_psd["bins"][0]["censored"])
        self.assertFalse(photo_psd["bins"][1]["censored"])

        # /simulate-psd 亦須沿用 min_surface，保持與 /psd 截斷資訊一致。
        sim_photo = self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": csv_100, "min_surface": 100}))
        self.assertFalse(sim_photo["psd"]["detection_floor_assumed"])
        self.assertAlmostEqual(sim_photo["psd"]["detection_floor_surface_px"], 100.0, places=12)
        self.assertAlmostEqual(sim_photo["psd"]["detection_floor_mm"] * 1000.0, 112.8379167096, places=2)
        self.assertTrue(sim_photo["psd"]["bins"][0]["censored"])

        # 非法 min_surface 一律 400。
        for bad_min in (0, -5, 0.5, 10001, "100", True, [], {}, float("nan"), float("inf")):
            with self.subTest(bad_min=bad_min):
                if isinstance(bad_min, float) and not np.isfinite(bad_min):
                    raw_body = '{"csv":"' + csv_100.replace("\n", "\\n") + '","min_surface":1e9999}'
                    self.request("/psd", raw_body, status=400)
                else:
                    self.request("/psd", json.dumps({"csv": csv_100, "min_surface": bad_min}), status=400)
                    self.request("/simulate-psd", json.dumps({**CUSTOM, "csv": csv_100, "min_surface": bad_min}), status=400)


if __name__ == "__main__":
    unittest.main()
