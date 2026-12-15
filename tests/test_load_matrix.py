import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_report import profile
from load_matrix import cases
from portfolio import REPORT_PROFILES, write_portfolio
from check_analytics import audit


class MatrixTest(unittest.TestCase):
    def test_scale_and_tune(self):
        scale = list(cases("scale", 1, 1, 8192, 4096, 2048, 5))
        self.assertEqual([c["NT_WORKERS"] for _, c in scale], [1, 2, 4, 8])
        for _, config in scale:
            self.assertEqual(config["NT_THREADS"] * config["NT_WORKERS"], 8)
            self.assertEqual(config["NT_ACTIVE"], 1)
        for _, config in cases("tune", 4, 1, 8192, 2048, 2048, 5):
            self.assertLessEqual(config["NT_ACTIVE"], 2)
            self.assertLessEqual(config["NT_GROUP"], config["NT_BATCH"])
            self.assertLessEqual(len(config.items()-dict(scale[2][1], NT_GROUP=2048).items()), 1)
        self.assertEqual(len(list(cases("repeat", 4, 1, 8192, 2048, 2048, 5))), 3)

    def test_worker_metrics_are_scoped(self):
        selected, data = profile(["dispatch_s3 run_id=x task_id=a batch_id=y mono_ns=1",
                                  "verify_s3 verify_us=123"],
                                 "cashflow-1 | task_id=a start_ns=1000001 calc_us=9\n"
                                 "cashflow-1 | task_id=a upload_bytes=100\n"
                                 "cashflow-2 | task_id=b upload_bytes=200", 2)
        self.assertEqual(len(selected), 2)
        self.assertEqual(data["dispatch_to_worker_ms"], [1])
        self.assertEqual(data["uploaded_bytes_per_second"], 50)
        self.assertEqual(data["stage_sums"]["verify_us"], 123)

    def test_workloads(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "portfolio.yml"
            for name in REPORT_PROFILES:
                write_portfolio(path, name, "test", 256)
                data = path.read_text()
                self.assertIn("deals: 256", data)
                if name in {"annuity", "prepayment", "dense"}:
                    self.assertIn("discriminator_mix:\n  ANN: 1\n", data)
                if name in {"floating", "dense"}:
                    self.assertIn("float_rate:\n  share: 1\n", data)

    @patch("check_analytics.query")
    def test_sql_audit_detects_one_decimal_unit(self, query):
        report = dict(rows=14, deals=1, totals=[
            dict(currency="643", scenario="base", bucket=b, npv="100000000000.00000001", delta="0")
            for b in ["1d", "all"]])
        generation = "00000000-0000-0000-0000-000000000001"
        query.side_effect = ["14 1", "0", "643 base 1d 100000000000.00000001"]
        audit(generation, report)
        query.side_effect = ["14 1", "0", "643 base 1d 100000000000.00000002"]
        with self.assertRaises(ValueError):
            audit(generation, report)
