import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from market_snapshot import parse_curve, parse_rates
from portfolio import write_portfolio


class SnapshotTest(unittest.TestCase):
    def test_as_of(self):
        html = """
        <td>01.09.2022</td><td>9,00</td>
        <td>31.08.2022</td><td>8,00</td>
        <td>30.08.2022</td><td>8,00</td>
        """
        self.assertEqual(parse_rates(html, date(2022, 8, 31)),
                         {"CBKEY1M": [{"from": "2022-08-30", "value": .08}]})
        with self.assertRaises(ValueError):
            parse_rates(html, date(2022, 9, 2))

    def test_curve_matches_date(self):
        html = '<th>0,25</th><th>1</th></tr><a href="/">31.08.2022</a><td>7,71</td><td>7,69</td></tr>'
        self.assertEqual(parse_curve(html, date(2022, 8, 31)), [[.25, 7.71], [1, 7.69]])
        with self.assertRaises(ValueError):
            parse_curve(html, date(2022, 9, 1))

    def test_floating_workload(self):
        from portfolio import REPORT_DATE, KEY_RATE
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "portfolio.yml"
            write_portfolio(path, "floating", "market-check", 256)
            text = path.read_text()
        self.assertIn(f"report_date: {REPORT_DATE}", text)
        self.assertIn(f"ingest_date: {REPORT_DATE}", text)
        self.assertIn(f"base_rate: {{ min: {KEY_RATE}, max: {KEY_RATE} }}", text)
        self.assertNotIn("RUONIA", text)
