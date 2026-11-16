"""校準狀態的共同還原與展示／評估相容性。"""

import csv
import dataclasses
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from pour_over import calibrated_state
from pour_over.benchmark import DEFAULT_BENCHMARK_CASES, _load_measured_benchmark_state
from pour_over.calibrated_state import (
    DEFAULT_MEASURED_FLOW_CSV,
    DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
    canonical_case_dir,
    load_calibrated_state,
    summary_path_for,
)
from pour_over.params import RoastProfile, V60Params
from pour_over.showcase_state import latest_calibrated_params


class CalibratedStateTests(unittest.TestCase):
    def _summary(self, **changes):
        with Path(DEFAULT_MEASURED_FLOW_FIT_SUMMARY).open(encoding="utf-8", newline="") as stream:
            summary = next(csv.DictReader(stream))
        summary.update(changes)
        return summary

    def _write_summary(self, root, summary):
        path = Path(root) / "summary.csv"
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(summary))
            writer.writeheader()
            writer.writerow(summary)
        return path

    def _assert_same_params(self, actual, expected):
        for field in dataclasses.fields(expected):
            with self.subTest(field=field.name):
                left, right = getattr(actual, field.name), getattr(expected, field.name)
                if isinstance(left, np.ndarray) or isinstance(right, np.ndarray):
                    np.testing.assert_array_equal(left, right)
                else:
                    self.assertEqual(left, right)

    def test_four_cases_share_the_same_restoration_rules(self):
        for case in DEFAULT_BENCHMARK_CASES:
            with self.subTest(case=case):
                summary = summary_path_for(case)
                evaluated = load_calibrated_state(case, summary)
                displayed = load_calibrated_state(case, summary, for_showcase=True)
                self._assert_same_params(displayed.params, evaluated.params)

    def test_showcase_uses_the_shared_canonical_case(self):
        state = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, DEFAULT_MEASURED_FLOW_FIT_SUMMARY)
        self._assert_same_params(latest_calibrated_params(), state.params)
        self.assertEqual(canonical_case_dir(), Path(DEFAULT_MEASURED_FLOW_CSV).resolve().parent)

    def test_reload_preserves_frozen_prior_and_actual_live_count(self):
        state = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, DEFAULT_MEASURED_FLOW_FIT_SUMMARY)
        params, info = _load_measured_benchmark_state(
            DEFAULT_MEASURED_FLOW_CSV, DEFAULT_MEASURED_FLOW_FIT_SUMMARY,
            refit=False, verbose=False,
        )
        self._assert_same_params(params, state.params)
        self.assertEqual(state.k_beta_prior_psd, float(state.summary["k_beta_prior_psd"]))
        self.assertEqual(info["k_beta_prior_psd"], state.k_beta_prior_psd)
        self.assertEqual(info["fit_live_param_names"], state.fit_live_param_names)
        self.assertEqual(info["n_fit_params"], state.n_fit_params)
        self.assertEqual(info["tau_lag_s"], state.tau_lag_s)

    def test_model_values_win_over_search_settings(self):
        summary = self._summary(pref_flow_open_rate_fit="0.0", pref_flow_open_rate_fixed="0.25",
                                pref_flow_tau_decay_fit="5.0", pref_flow_tau_decay_fixed="3.0")
        with tempfile.TemporaryDirectory() as root:
            path = self._write_summary(root, summary)
            for showcase in (False, True):
                state = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, path, for_showcase=showcase)
                self.assertEqual(state.params.pref_flow_open_rate, 0.0)
                self.assertEqual(state.params.pref_flow_tau_decay, 5.0)

    def test_legacy_summary_does_not_restore_frozen_max_ey_or_residual(self):
        summary = self._summary(max_EY_fit="0.99", sat_rel_perm_residual_fit="0.18",
                                extraction_fit_param_names="", extraction_fit_param_values="",
                                k_ext_slow_coef_fit="999", k_ext_fast_coef_fit="999")
        with tempfile.TemporaryDirectory() as root:
            path = self._write_summary(root, summary)
            for showcase in (False, True):
                state = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, path, for_showcase=showcase)
                self.assertEqual(state.params.max_EY, V60Params.for_roast(RoastProfile.LIGHT).max_EY)
                self.assertEqual(state.params.sat_rel_perm_residual, 0.0)

    def test_legacy_thermal_fallback_is_evaluation_only(self):
        summary = self._summary(U_liquid_dripper_fit="", lambda_liquid_dripper_fit="0.00123",
                                server_cooling_lambda_fit="", lambda_server_ambient="0.00456")
        with tempfile.TemporaryDirectory() as root:
            path = self._write_summary(root, summary)
            evaluated = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, path)
            displayed = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, path, for_showcase=True)
            self.assertEqual(evaluated.params.lambda_liquid_dripper, 0.00123)
            self.assertEqual(evaluated.params.lambda_server_ambient, 0.00456)
            self.assertNotEqual(displayed.params.lambda_liquid_dripper, 0.00123)
            self.assertNotEqual(displayed.params.lambda_server_ambient, 0.00456)

    def test_missing_summary_fails_evaluation_but_keeps_showcase_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / "missing.csv"
            with self.assertRaises(FileNotFoundError):
                load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, missing)
            displayed = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, missing, for_showcase=True)
            self.assertEqual(displayed.summary, {})
            self.assertEqual(displayed.params.k, V60Params.for_roast(RoastProfile.LIGHT).k)
            self.assertTrue(Path(displayed.params.psd_bins_csv_path).exists())

    def test_showcase_missing_psd_keeps_default_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            with patch.object(calibrated_state, "data_dir", return_value=Path(root)):
                state = load_calibrated_state(Path(root) / "missing.csv",
                                              Path(root) / "missing_summary.csv", for_showcase=True)
            self._assert_same_params(state.params, V60Params())
            self.assertIsNone(state.profile)

    def test_showcase_missing_flow_keeps_measured_baseline_defaults(self):
        with tempfile.TemporaryDirectory() as root:
            bins = Path(root) / "kinu29_psd_bins.csv"
            shutil.copyfile(canonical_case_dir() / bins.name, bins)
            state = load_calibrated_state(Path(root) / "missing_flow.csv",
                                          Path(root) / "missing_summary.csv", for_showcase=True)
            self.assertEqual(state.params.psd_bins_csv_path, str(bins))
            self.assertEqual(state.params.h_bed, 0.053)
            self.assertEqual(state.params.T_amb, 23.0 + 273.15)
            self.assertIsNone(state.profile)

    def test_showcase_invalid_optional_values_keep_defaults(self):
        summary = self._summary(k_fit="invalid", sat_rel_perm_exp_fit="-1",
                                extraction_fit_param_names="tau_tort", extraction_fit_param_values="invalid")
        with tempfile.TemporaryDirectory() as root:
            path = self._write_summary(root, summary)
            state = load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, path, for_showcase=True)
            base = V60Params.for_roast(RoastProfile.LIGHT)
            self.assertEqual(state.params.k, base.k)
            self.assertEqual(state.params.sat_rel_perm_exp, base.sat_rel_perm_exp)
            self.assertEqual(state.params.tau_tort, base.tau_tort)
            with self.assertRaises(ValueError):
                load_calibrated_state(DEFAULT_MEASURED_FLOW_CSV, path)

    def test_summary_lookup_keeps_legacy_filename_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            case = Path(root) / "sample_flow_profile.csv"
            legacy = Path(root) / "sample_flow_fit_old_summary.csv"
            legacy.touch()
            self.assertEqual(summary_path_for(case), legacy.resolve())
            preferred = Path(root) / "sample_flow_fit_summary.csv"
            preferred.touch()
            self.assertEqual(summary_path_for(case), preferred.resolve())


if __name__ == "__main__":
    unittest.main()
