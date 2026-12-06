"""REQ-08 and NFR-05: the owner's cash-flow report and its plain-language summary."""
import random
import unittest
from datetime import date, datetime, timedelta

from support import RestaurantTestCase

FLOAT = 20000
START = date(2026, 11, 30)


class WeekTestCase(RestaurantTestCase):
    def run_week(self, review_all=True):
        """Seven days of random sales and two bills. Keeps an independent tally to compare against."""
        rng = random.Random(7)
        self.manual_in = self.manual_out = 0
        for offset in range(7):
            day = START + timedelta(days=offset)
            self.clock.current = datetime(day.year, day.month, day.day, 11)
            cash = 0
            for i in range(rng.randint(4, 9)):
                self.clock.advance(minutes=15)
                price = rng.randint(800, 6000)
                method = rng.choice(["cash", "card", "check", "epay"])
                self.serve_and_pay(f"T{i % 6 + 1}", method=method, items=(("Meal", 1, price),))
                self.manual_in += price
                cash += price if method == "cash" else 0
            self.app.reconciliation.record_drawer_count(self.staff.host, FLOAT, FLOAT + cash, day.isoformat())
            self.app.reconciliation.run(self.staff.gm, day.isoformat())
            if review_all or offset < 5:
                self.app.reconciliation.review(self.staff.gm, day.isoformat())
        for amount, cat, offset in [(90000, "payroll", 6), (31500, "vendor", 2)]:
            self.app.reports.record_outflow(self.staff.owner, cat, amount, "Weekly bill",
                                            (START + timedelta(days=offset)).isoformat())
            self.manual_out += amount
        return self.app.reports.cash_flow(self.staff.owner, START.isoformat(),
                                          (START + timedelta(days=6)).isoformat())


class REQ08CashFlowReport(WeekTestCase):
    def test_weekly_report_matches_independent_manual_count_within_five_dollars(self):
        report = self.run_week()
        self.assertLessEqual(abs(report.total_in - self.manual_in), 500)
        self.assertLessEqual(abs(report.total_out - self.manual_out), 500)
        self.assertLessEqual(abs(report.net - (self.manual_in - self.manual_out)), 500)
        self.assertEqual(len(report.days), 7)

    def test_report_is_final_only_when_every_day_is_signed_off(self):
        self.assertEqual(self.run_week(review_all=True).label, "Final")

    def test_unreviewed_days_make_the_report_a_candidate(self):
        report = self.run_week(review_all=False)
        self.assertEqual(report.label, "Candidate")
        self.assertIn("2 day(s) still need a manager's review", " ".join(report.summary))


class NFR05PlainLanguage(WeekTestCase):
    def test_summary_states_the_cash_position_in_everyday_words(self):
        report = self.run_week()
        text = " ".join(report.summary).lower()
        self.assertIn("cash position:", text)
        self.assertRegex(text, r"(up|down) \$[\d,]+\.\d\d for the period")
        for jargon in ("debit", "credit", "accrual", "ledger", "liabilit", "variance"):
            self.assertNotIn(jargon, text)

    def test_drawer_shortage_is_explained_with_its_follow_up_state(self):
        self.serve_and_pay("T1", method="cash")
        today = self.clock().date().isoformat()
        self.app.reconciliation.record_drawer_count(self.staff.host, FLOAT, FLOAT + 1750 - 2000, today)
        self.app.reconciliation.run(self.staff.gm, today)
        report = self.app.reports.cash_flow(self.staff.owner, today, today)
        self.assertIn("The cash drawer was $20.00 short on Fri Dec 4 (still being looked into).", report.summary)


if __name__ == "__main__":
    unittest.main()
