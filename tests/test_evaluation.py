"""量測評估的 interface 與單向依賴契約。"""

import ast
import unittest
from pathlib import Path

import numpy as np

from pour_over import evaluation, fit_config, fitting
from pour_over.params import RoastProfile, V60Params


CANONICAL = Path("data/kinu_29_light/4:12/kinu29_light_20g_flow_profile.csv")
LOG_CASE = Path("data/kinu_29_light/4:11/kinu29_light_20g_flow_profile.csv")


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        params = V60Params.for_roast(RoastProfile.LIGHT)
        cls.results = {
            path: evaluation.evaluate_measured_flow_fit(
                path, params, fit_config.TAU_LAG_FIXED_S,
            )
            for path in (CANONICAL, LOG_CASE)
        }

    def test_residual_vector_is_the_scored_objective(self):
        for path, result in self.results.items():
            with self.subTest(case=path):
                self.assertAlmostEqual(
                    float(np.sum(result["residuals"] ** 2)), result["chi2"], places=9,
                )
                self.assertNotIn("velocity", result["chi2_terms"])
                self.assertNotIn("retention", result["chi2_terms"])
                self.assertNotIn("tau_lag", result["chi2_prior_terms"])
                self.assertIn("velocity_rmse", result)

    def test_final_cup_volume_and_provenance_use_prepared_measurements(self):
        for path, result in self.results.items():
            with self.subTest(case=path):
                case = evaluation.prepare_measured_case(path)
                last = np.flatnonzero(case["fit_mask_full"])[-1]
                self.assertEqual(result["v_out_final_obs_ml"], case["v_out_obs_full"][last])
                self.assertEqual(result["preprocess_corrections"], case["preprocess_corrections"])
                self.assertEqual(result["profile_source"], case["profile_source"])

    def test_legacy_imports_share_the_same_implementation(self):
        self.assertIs(fitting.evaluate_measured_flow_fit, evaluation.evaluate_measured_flow_fit)
        self.assertIs(fitting._prepare_measured_case, evaluation.prepare_measured_case)
        self.assertIs(fitting._chi2_evaluate, evaluation.evaluate_case)
        self.assertIs(fitting.MEASUREMENT_SIGMA, fit_config.MEASUREMENT_SIGMA)

    def test_evaluation_and_plotting_do_not_depend_on_optimizer(self):
        root = Path(evaluation.__file__).parent
        for name in ("evaluation", "fit_config", "viz", "calibrated_state"):
            with self.subTest(module=name):
                tree = ast.parse((root / f"{name}.py").read_text(encoding="utf-8"))
                imports = {
                    node.module for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.level == 1
                }
                self.assertNotIn("fitting", imports)
                if name in ("evaluation", "fit_config", "calibrated_state"):
                    self.assertNotIn("viz", imports)


if __name__ == "__main__":
    unittest.main()
