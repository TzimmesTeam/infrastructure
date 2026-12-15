import unittest

from scripts.compare_reference import compare


class ReferenceTest(unittest.TestCase):
    def test_occurrences_and_precision(self):
        first = dict(deal_id="1", date="2022-01-01", event_type="payment",
                     amount="9007199254740993,01", rate="")
        second = dict(first, amount="1")
        other = dict(first, date="2022-02-01")
        expected = [first, second, other]
        self.assertFalse(compare(expected, [first, dict(second, amount="1.00"), other]))
        self.assertEqual(compare(expected, [first, other]), {"missing": 1})
        self.assertEqual(compare(expected, expected + [other]), {"duplicate": 1})
        self.assertEqual(compare(expected, [other, first, second]), {"order": 1})
        self.assertEqual(compare(expected, [second, first, other]), {"different: amount": 2})
        changed = dict(first, amount="9007199254740993.02", rate="0", extra="")
        self.assertEqual(compare([first], [changed]), {
            "different: amount": 1, "different: rate": 1, "unmatched column: extra": 1})
        self.assertEqual(compare([first], [other]), {"missing": 1, "unexpected": 1})
