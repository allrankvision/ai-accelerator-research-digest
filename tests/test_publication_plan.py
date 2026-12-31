import unittest
from datetime import date

from scripts.publication_plan import plan


class PublicationPlanTest(unittest.TestCase):
    def test_week(self):
        week = [plan(date(2027, 1, d)) for d in range(4, 11)]
        self.assertTrue(all(p["scan"] and not p["monthly"] for p in week))
        self.assertEqual([i for i, p in enumerate(week) if p["edition"]], [0, 3])

    def test_month_end(self):
        for year, month, last in [(2027, 1, 31), (2027, 2, 28), (2028, 2, 29), (2027, 4, 30)]:
            self.assertIsNone(plan(date(year, month, last - 1))["monthly"])
            self.assertEqual(plan(date(year, month, last))["monthly"], f"{year}-{month:02}")

    def test_both_deliverables(self):
        result = plan(date.fromisoformat("2027-05-31"))
        self.assertTrue(result["edition"] and result["monthly"])
