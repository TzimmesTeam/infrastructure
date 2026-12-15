import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_report import SCENARIOS, measure
from summary_probe import probe


class BenchmarkTest(unittest.TestCase):
    def setUp(self):
        self.run = dict(run_id="r", native_s3=True, state="succeeded", results_ready=True,
                        report_revision="sha", total_deals=2, total_batches=2)
        summary = dict(run_id="r", deals=2, rows=14, totals=[dict(scenario=s) for s in SCENARIOS])
        self.reading = dict(run_id="r", summary_ns=100_000_000_001,
                            response=dict(revision="sha", summary=summary))
        self.events = [
            "msg=dispatch_s3 run_id=r task_id=a batch_id=x mono_ns=1",
            "msg=dispatch_s3 run_id=r task_id=a batch_id=x mono_ns=2",
            "msg=dispatch_s3 run_id=r task_id=b batch_id=y mono_ns=3",
            "msg=accepted_s3 run_id=r task_id=b batch_id=y mono_ns=4",
            "msg=dispatch_s3 run_id=r task_id=c batch_id=x mono_ns=5",
            "msg=accepted_s3 run_id=r task_id=c batch_id=x mono_ns=6",
        ]

    def test_deadline_includes_retries(self):
        result = measure(self.run, self.reading, self.events, 2)
        self.assertTrue(result["within_100s"])
        self.assertEqual(result["slowest_batch"], "x")
        self.assertEqual((result["retries"], result["republishes"]), (1, 1))
        self.reading["summary_ns"] += 1
        self.assertFalse(measure(self.run, self.reading, self.events, 2)["within_100s"])

    def test_compose_interleaves_replica_logs(self):
        result = measure(self.run, self.reading, reversed(self.events), 2)
        self.assertEqual(result["dispatch_ns"], 1)
        with self.assertRaises(RuntimeError):
            measure(self.run, self.reading, self.events[:4] + self.events[5:], 2)

    def test_missing_or_duplicate_acceptance(self):
        for events in (self.events[:-1], self.events + self.events[-1:]):
            with self.assertRaises(RuntimeError):
                measure(self.run, self.reading, events, 2)

    def test_missing_scenario(self):
        self.reading["response"]["summary"]["totals"].pop()
        with self.assertRaises(RuntimeError):
            measure(self.run, self.reading, self.events, 2)

    @patch("summary_probe.time.sleep")
    @patch("summary_probe.urlopen")
    def test_first_complete_ui_read(self, get, sleep):
        def reply(status, data):
            body = io.BytesIO(json.dumps(data).encode())
            body.status = status
            return body

        get.side_effect = [reply(200, dict(self.run, snapshot_id="s")),
                           reply(202, {"state": "reporting"}), reply(200, self.reading["response"])]
        self.assertEqual(probe("s", 5)["response"], self.reading["response"])
        self.assertEqual(get.call_args.args[0], "http://report-ui:8080/v1/runs/r/summary")
