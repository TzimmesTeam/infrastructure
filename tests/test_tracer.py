import csv
import io
import unittest
from devops.apps.dashboard.tracer import render, Mismatch


class TraceTest(unittest.TestCase):
    def setUp(self):
        self.lines = [
            "opening 0 100 0 3",
            "interval interest 0 1 100 0.1 365 0.0273972602739726",
            "event 0 interest 1 1 100 100 0.1 0.1 0.0273972602739726 0",
            "event 1 principal 1 1 100 80 0.1 0.1 20 0",
            "event 2 prepayment 1 1 80 72 0.1 0.1 8 0",
            "event 3 repricing 1 1 72 72 0.1 0.08 0.08 0",
            "check 0 0.027397 72", "check 1 20 72", "check 2 8 72", "check 3 0.08 72",
        ]
        self.events = [dict(deal="1", currency="643", date="1970-01-02", scenario="base",
                            days="1", bucket="1d", pv="", balance="72", sequence=str(i),
                            amount=amount, event=event)
                       for i, (event, amount) in enumerate([("interest", "0.027397"),
                                                           ("principal", "20"),
                                                           ("prepayment", "8"),
                                                           ("repricing", "0.08")])]

    def rows(self):
        data = render("run", "revision", "1", "base", self.lines, self.events)
        return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig")), delimiter=";"))

    def test_intra_day_balances_and_non_cash_reset(self):
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual(float(rows[1]["year_fraction"]), 1/365)
        self.assertEqual(float(rows[3]["balance_after"]), 80)
        self.assertEqual(float(rows[3]["balance_end_of_day"]), 72)
        self.assertEqual(float(rows[4]["prepayment_fraction"]), 0.1)
        self.assertEqual(rows[5]["cash_amount"], "0")
        self.assertEqual(rows[5]["rate_after"], "0.08")

    def test_refuse_different_or_missing_payment(self):
        self.events[2]["amount"] = "9"
        with self.assertRaises(Mismatch):
            self.rows()
        self.events.pop(2)
        with self.assertRaises(Mismatch):
            self.rows()
