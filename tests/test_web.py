import http.client
import json
import threading
import unittest
from contextlib import closing
from dataclasses import replace

import numpy as np

from pour_over import PourProtocol, simulate_brew, web
from pour_over.calibrated_state import (
    CANONICAL_FLOW_CSV_NAME, canonical_case_dir, load_calibrated_state, summary_path_for,
)
from pour_over.evaluation import evaluate_measured_flow_fit, prepare_measured_case
from pour_over.fit_config import SOLVER_FINE
from pour_over.measured_io import MEASURED_VESSEL_EQUIV_ML, STOP_TOL_ML
from pour_over.observation import apply_outflow_lag, model_level_stop_time


CUSTOM = {"temperature": 88, "pours": [[0, 60, 10], [45, 240, 35]]}


class WebTest(unittest.TestCase):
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
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=10)
        self.addCleanup(conn.close)
        if body is not None:
            headers.setdefault("Content-Type", "application/json")
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        self.assertEqual(response.status, status)
        data = response.read()
        return json.loads(data) if response.getheader("Content-Type").startswith("application/json") else data

    def test_video_replay(self):
        result = self.request("/baseline")
        case = self.case
        state = self.state
        reference = evaluate_measured_flow_fit(
            self.path, state.params, state.tau_lag_s, solver=SOLVER_FINE,
            k_beta_prior_psd=state.k_beta_prior_psd, n_fit_params=state.n_fit_params,
        )
        self.assertEqual(case["profile_source"], "video")
        self.assertEqual(result["curve"]["inlet"], reference["sim"]["v_in_ml"].tolist())
        self.assertEqual(result["curve"]["outlet"], reference["obs_layer"]["v_cup_ml"].tolist())
        self.assertEqual(result["starts"], case["protocol"].pour_start_times())
        self.assertEqual([row[2] for row in result["pours"]], [7, 10, 8, 10, 12])
        self.assertAlmostEqual(sum(row[1] for row in result["pours"]), case["v_in_obs_full"][-1])
        self.assertEqual(result["stop"], reference["stop_model_s"])
        self.assertEqual(result["cup_temp"], reference["mixed_cup_temp_C"])
        self.assertEqual(result["calibrated_tds"], reference["final_tds_gl_pred"])
        self.assertEqual(result["measured"]["volume"], case["v_out_final_obs_ml"])
        self.assertEqual(result["measured"]["time"], case["t_obs_full"][case["fit_mask_full"]].tolist())
        self.assertEqual(result["measured"]["thermal_time"], case["server_series_t"].tolist())
        self.assertEqual((result["volume_time"], result["temp_time"]), (125, 132))
        self.assertAlmostEqual(result["volume"], np.interp(
            125, reference["sim"]["t"], reference["obs_layer"]["v_cup_ml"]))
        self.assertAlmostEqual(result["tds"], 1000 * reference["m_extracted_pred_g"] / result["volume"])
        self.assertAlmostEqual(result["ey"], np.interp(125, reference["sim"]["t"], reference["sim"]["EY_pct"]))

    def test_custom_and_reset(self):
        before = self.request("/baseline")
        result = self.request("/simulate", json.dumps(CUSTOM))
        self.assertNotIn("measured", result)
        self.assertNotIn("calibrated_tds", result)
        self.assertEqual(result["starts"], [0, 45])
        self.assertEqual(result["volume_time"], 180)
        self.assertEqual(result["temp_time"], 180)
        params = replace(self.state.params, T_brew=361.15)
        protocol = PourProtocol(pours=CUSTOM["pours"])
        sim = simulate_brew(params, protocol, t_end=180, **SOLVER_FINE)
        layer = apply_outflow_lag(
            sim, self.state.tau_lag_s, ambient_temp_C=self.case["ambient_temp_C"],
            vessel_equivalent_ml=MEASURED_VESSEL_EQUIV_ML,
            lambda_server_ambient=params.lambda_server_ambient,
        )
        self.assertEqual(result["volume"], layer["v_cup_ml"][-1])
        self.assertEqual(result["cup_temp"], layer["T_server_C"][-1])
        self.assertEqual(result["ey"], sim["EY_pct"][-1])
        self.assertAlmostEqual(result["tds"], 1000 * sim["M_extracted_g"][-1] / result["volume"])
        self.assertEqual(result["stop"], model_level_stop_time(
            layer, sim["t"], np.arange(181), np.ones(181, bool), protocol.last_pour_end()))
        self.assertEqual(self.request("/baseline"), before)

    def test_remove_dripper_before_stop(self):
        # CUSTOM 不移開時約 105 s 停流；90 s 移開時仍在出液。
        full = self.request("/simulate", json.dumps(CUSTOM))
        result = self.request("/simulate", json.dumps(dict(CUSTOM, remove_at=90)))
        self.assertEqual(result["remove_at"], 90)
        self.assertEqual((result["volume_time"], result["temp_time"]), (90, 90))
        self.assertEqual(result["curve"]["time"][-1], 90)
        self.assertLess(result["volume"], full["volume"])
        self.assertTrue(result["valid_cup"])
        self.assertIsNone(result["stop"])
        self.assertGreater(result["left_in_dripper"], 0)
        self.assertEqual(result["left_in_dripper"], result["curve"]["retention"][-1])
        params = replace(self.state.params, T_brew=361.15)
        sim = simulate_brew(params, PourProtocol(pours=CUSTOM["pours"]), t_end=90, **SOLVER_FINE)
        layer = apply_outflow_lag(
            sim, self.state.tau_lag_s, ambient_temp_C=self.case["ambient_temp_C"],
            vessel_equivalent_ml=MEASURED_VESSEL_EQUIV_ML,
            lambda_server_ambient=params.lambda_server_ambient,
        )
        self.assertEqual(result["volume"], layer["v_cup_ml"][-1])
        self.assertEqual(result["cup_temp"], layer["T_server_C"][-1])
        # 杯中溶質依體積對應，不含出口暫存中的溶質。
        mass = np.interp(layer["v_cup_ml"][-1], sim["v_out_ml"], sim["M_extracted_g"])
        self.assertIsNotNone(result["tds"])
        self.assertAlmostEqual(result["tds"], mass / (result["volume"] * 1e-3), places=12)
        self.assertAlmostEqual(result["ey"], mass * 100 / params.dose_g, places=12)
        self.assertLess(mass, sim["M_extracted_g"][-1])

    def test_remove_dripper_absent_or_null_unchanged(self):
        absent = self.request("/simulate", json.dumps(CUSTOM))
        null = self.request("/simulate", json.dumps(dict(CUSTOM, remove_at=None)))
        self.assertEqual(null, absent)
        self.assertIsNone(absent["remove_at"])
        self.assertIsNone(absent["left_in_dripper"])
        self.assertEqual((absent["volume_time"], absent["temp_time"]), (180, 180))
        self.assertEqual(absent["curve"]["time"][-1], 180)

    def test_remove_dripper_invalid(self):
        # CUSTOM 最後一段於 80 s 結束；移開不得早於此。
        for remove_at in (0, 0.5, 181, "90", True, [], {}, 79, 79.9):
            with self.subTest(remove_at=remove_at):
                result = self.request("/simulate", json.dumps(dict(CUSTOM, remove_at=remove_at)), 400)
                self.assertIn("移開濾杯", result["error"])
        for literal in ("NaN", "Infinity", "-Infinity"):
            body = json.dumps(CUSTOM)[:-1] + f',"remove_at":{literal}}}'
            self.request("/simulate", body, 400)
        self.assertEqual(self.request("/simulate", json.dumps(dict(CUSTOM, remove_at=80)))["remove_at"], 80)

    def test_remove_dripper_float_boundary(self):
        # 0.1 + 1.1 = 1.2000000000000002：與注水結束「相等」須接受，確實較早須拒絕。
        pours = [[0.1, 10, 1.1]]
        result = self.request("/simulate", json.dumps({"temperature": 92, "pours": pours, "remove_at": 1.2}))
        self.assertEqual(result["remove_at"], 1.2)
        self.assertEqual(result["curve"]["time"][-1], 1.2)
        for remove_at in (1.1999, 1.2 - 1e-6):
            with self.subTest(remove_at=remove_at):
                self.request("/simulate", json.dumps({"temperature": 92, "pours": pours, "remove_at": remove_at}), 400)

    def test_truncated(self):
        for pour in ([150, 300, 30], [175, 100, 5]):
            with self.subTest(pour=pour):
                result = self.request("/simulate", json.dumps({"temperature": 92, "pours": [pour]}))
                self.assertTrue(result["valid_cup"])
                self.assertIsNone(result["stop"])
                self.assertIsNone(result["tds"])
                self.assertIsNotNone(result["cup_temp"])
                self.assertEqual(result["curve"]["time"][-1], 180)

    def test_insufficient_cup(self):
        for volume in (1, 5, 10, 15):
            with self.subTest(volume=volume):
                body = json.dumps({"temperature": 92, "pours": [[0, volume, 5]]})
                result = self.request("/simulate", body)
                self.assertLessEqual(result["volume"], STOP_TOL_ML)
                self.assertFalse(result["valid_cup"])
                for key in ("stop", "tds", "cup_temp"):
                    self.assertIsNone(result[key])

    def test_invalid(self):
        for pours in ([], [[0, 10, 0]], [[-1, 10, 3]], [[0, 10, 1], [0.5, 20, 4]],
                      [[175, 100, 10]], [[0, 1e20, 10]], [[0, -1, 2]], [[0, 10, True]],
                      [[0, 10, 5]] * 20, [[0, 10]], [[0, "10", 5]], [[0, 10, 1e-20]],
                      [[0, 300, 20], [40, 250, 20]], [[0, 100, 4]]):
            with self.subTest(pours=pours):
                self.request("/simulate", json.dumps(dict(CUSTOM, pours=pours)), 400)
        for temp in (True, "92", 110, -3, float("nan"), float("inf")):
            self.request("/simulate", json.dumps(dict(CUSTOM, temperature=temp)), 400)
        for body in ("{", "null", "{}", "[]", '{"temperature":1e9999}', json.dumps(dict(CUSTOM, dose=25))):
            self.request("/simulate", body, 400)

    def test_http(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertIn(b'link rel="icon" href="data:,"', self.request("/"))
        for path in ("/", "/app.css", "/app.js"):
            self.assertTrue(self.request(path))
        for path in ("/README.md", "/../data", "/%2e%2e/README.md", "/app.html", "/simulate"):
            self.request(path, status=404)
        self.request("/simulate", " " * 4097, 413)
        self.request("/simulate", "{}", 415, **{"Content-Type": "text/plain"})
        self.request("/simulate", "{}", 403, Origin="https://example.org")
        self.request("/baseline", status=403, Host="example.org")

    def test_header_boundaries(self):
        host = f"127.0.0.1:{self.server.server_port}"
        origin = f"http://{host}"
        for status, headers in (
            (403, [("Host", host), ("Content-Length", "2")]),
            (403, [("Origin", origin), ("Origin", origin), ("Content-Length", "2")]),
            (400, [("Content-Length", "²")]),
            (400, [("Content-Length", "2"), ("Content-Length", "2")]),
            (400, [("Transfer-Encoding", "chunked"), ("Content-Length", "2")]),
            (400, []),
        ):
            with self.subTest(headers=headers):
                with closing(http.client.HTTPConnection(*self.server.server_address, timeout=5)) as conn:
                    conn.putrequest("POST", "/simulate")
                    conn.putheader("Content-Type", "application/json")
                    for name, value in headers:
                        conn.putheader(name, value)
                    conn.endheaders()
                    response = conn.getresponse()
                    self.assertEqual(response.status, status)
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
                    self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
                    self.assertIn("error", json.loads(response.read()))

    def test_overload(self):
        with web.LocalServer((web.HOST, 0), web.Handler) as other:
            self.assertIsNot(other.slots, self.server.slots)
        # 保留全部計算名額，避免依賴執行緒排程重現過載。
        for _ in range(4):
            self.assertTrue(self.server.slots.acquire(blocking=False))
            self.addCleanup(self.server.slots.release)
        self.assertIn("error", self.request("/simulate", json.dumps(CUSTOM), 503))
        self.assertTrue(self.request("/baseline"))
