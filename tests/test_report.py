import json
import tempfile
import unittest
from pathlib import Path

from pour_over.report import artifact_record, discover_figure_artifacts, write_benchmark_report
from pour_over.benchmark import _load_measured_benchmark_state


class ReportTests(unittest.TestCase):
    def test_artifact_record_marks_existing_artifact_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.csv"
            artifact = root / "summary.csv"
            source.write_text("source\n", encoding="utf-8")
            artifact.write_text("artifact\n", encoding="utf-8")

            record = artifact_record(artifact, source_paths=[source])

            self.assertTrue(record["exists"])
            self.assertTrue(record["fresh"])

    def test_report_writes_json_and_markdown_with_in_sample_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            json_path = root / "run.json"
            markdown_path = root / "run.md"
            report = write_benchmark_report(
                run_id="test-run",
                runtime_s=1.25,
                solver={"rtol": 1e-7, "atol": 1e-9, "max_step": 0.5},
                stages=[{"name": "stage", "status": "PASS", "runtime_s": 1.0, "outputs": []}],
                case_results=[{
                    "case_id": "case",
                    "status": "PASS",
                    "reduced_chi2": 1.0,
                    "residual_whiteness_pass": True,
                    "tds_error_gl": 0.1,
                }],
                identifiability={"judgement_rows": []},
                artifacts=[],
                json_path=json_path,
                markdown_path=markdown_path,
            )

            loaded = json.loads(json_path.read_text(encoding="utf-8"))
            markdown = markdown_path.read_text(encoding="utf-8")
            self.assertEqual(report["mode"], "primary_calibration+transfer_evaluation")
            self.assertEqual(loaded["overall_status"], "PASS")
            self.assertIn("not held-out prediction validation", markdown)

    def test_evaluation_refuses_missing_summary_instead_of_refitting(self):
        flow_csv = Path("data/kinu_29_light/4:12/kinu29_light_20g_flow_profile.csv")
        with tempfile.TemporaryDirectory() as tmp:
            missing_summary = Path(tmp) / "missing_summary.csv"
            with self.assertRaises(FileNotFoundError):
                _load_measured_benchmark_state(
                    flow_csv,
                    missing_summary,
                    refit=False,
                    verbose=False,
                )

    def test_existing_figures_are_discovered_as_report_artifacts(self):
        figures = discover_figure_artifacts(
            ".",
            primary_case_dir="data/kinu_29_light/4:12",
        )

        self.assertTrue(figures)
        self.assertTrue(all(item["kind"] == "figure" for item in figures))
        self.assertTrue(any(item["path"] == "v60_simulation.png" for item in figures))
        self.assertTrue(any("4:12" in item["path"] for item in figures))
        self.assertFalse(any("kinu_27_light" in item["path"] for item in figures))


if __name__ == "__main__":
    unittest.main()
