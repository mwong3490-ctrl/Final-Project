"""REQ-04, REQ-05 and NFR-04: daily reconciliation, escalation, and logged status changes."""
import unittest

from cashtrack import InvalidTransition, PermissionDenied, ReviewStatus, ValidationError

from support import DAY, RestaurantTestCase

FLOAT = 20000


class ReconciliationTestCase(RestaurantTestCase):
    def cash_day(self, tables=3, drawer_gap=0):
        """Serve `tables` cash checks of $17.50 and count the drawer with `drawer_gap` cents missing."""
        for n in range(1, tables + 1):
            self.serve_and_pay(f"T{n}", method="cash")
        self.app.reconciliation.record_drawer_count(self.staff.host, FLOAT, FLOAT + tables * 1750 + drawer_gap, DAY)


class REQ04DailySummary(ReconciliationTestCase):
    def test_deliberate_twenty_dollar_shortage_is_flagged(self):
        self.cash_day(drawer_gap=-2000)
        recon = self.app.reconciliation.run(self.staff.gm, DAY)
        self.assertEqual(recon.expected_sales_cents, 3 * 1750)
        self.assertEqual(recon.recorded_payments_cents, 3 * 1750)
        self.assertEqual(recon.drawer_variance_cents, -2000)
        self.assertEqual(recon.status, ReviewStatus.ESCALATED)
        self.assertTrue(any("$20.00 short" in f for f in recon.findings))

    def test_unpaid_check_shows_as_a_variance_between_both_sides(self):
        self.cash_day()
        self.serve("T4")  # billed, never paid
        recon = self.app.reconciliation.run(self.staff.gm, DAY)
        self.assertEqual(recon.sales_variance_cents, -1750)
        self.assertEqual(recon.status, ReviewStatus.ESCALATED)

    def test_balanced_day_waits_for_a_person_to_review_it(self):
        self.cash_day()
        recon = self.app.reconciliation.run(self.staff.gm, DAY)
        self.assertEqual(recon.status, ReviewStatus.PENDING)
        recon = self.app.reconciliation.review(self.staff.gm, DAY, "Counted twice.")
        self.assertEqual((recon.status, recon.reviewed_by), (ReviewStatus.REVIEWED, "Morgan GM"))

    def test_review_requires_a_drawer_count(self):
        self.serve_and_pay("T1")
        self.app.reconciliation.run(self.staff.gm, DAY)
        with self.assertRaises(InvalidTransition):
            self.app.reconciliation.review(self.staff.gm, DAY)

    def test_review_refuses_stale_figures(self):
        self.cash_day()
        self.app.reconciliation.run(self.staff.gm, DAY)
        self.serve_and_pay("T5")  # new sale after the run
        with self.assertRaises(InvalidTransition):
            self.app.reconciliation.review(self.staff.gm, DAY)


class REQ05EscalationQueue(ReconciliationTestCase):
    def setUp(self):
        super().setUp()
        self.cash_day(drawer_gap=-2000)
        self.app.reconciliation.run(self.staff.gm, DAY)

    def test_queue_is_visible_to_receptionist_and_manager(self):
        for who in (self.staff.host, self.staff.gm, self.staff.owner):
            self.assertEqual([r.business_date for r in self.app.reconciliation.queue(who)], [DAY])
        with self.assertRaises(PermissionDenied):
            self.app.reconciliation.queue(self.staff.sam)

    def test_stays_escalated_until_a_named_person_resolves_it(self):
        # Fixing the count does not clear the escalation by itself.
        self.app.reconciliation.record_drawer_count(self.staff.host, FLOAT, FLOAT + 3 * 1750, DAY)
        recon = self.app.reconciliation.run(self.staff.gm, DAY)
        self.assertEqual(recon.drawer_variance_cents, 0)
        self.assertEqual(recon.status, ReviewStatus.ESCALATED)
        with self.assertRaises(PermissionDenied):
            self.app.reconciliation.resolve(self.staff.host, DAY, "found it")
        with self.assertRaises(ValidationError):
            self.app.reconciliation.resolve(self.staff.gm, DAY, "   ")
        recon = self.app.reconciliation.resolve(self.staff.gm, DAY, "Miscounted a stack of $5s.")
        self.assertEqual((recon.status, recon.reviewed_by), (ReviewStatus.RESOLVED, "Morgan GM"))
        self.assertEqual(self.app.reconciliation.queue(self.staff.host), [])

    def test_closed_day_cannot_be_rerun(self):
        self.app.reconciliation.resolve(self.staff.gm, DAY, "Explained.")
        with self.assertRaises(InvalidTransition):
            self.app.reconciliation.run(self.staff.gm, DAY)


class NFR04ReviewStatusIsLogged(ReconciliationTestCase):
    def test_every_status_change_has_an_audit_entry_naming_the_user(self):
        self.cash_day()
        self.app.reconciliation.run(self.staff.gm, DAY)
        self.app.reconciliation.escalate(self.staff.host, DAY, "Guest says they were overcharged.")
        self.app.reconciliation.resolve(self.staff.owner, DAY, "Refund handled through the card processor.")
        entries = self.app.reports.audit_trail(self.staff.owner, "reconciliation", DAY)
        statuses = [(e.before["status"], e.after["status"], e.actor) for e in entries]
        self.assertEqual(statuses, [(None, "Pending", "Morgan GM"),
                                    ("Pending", "Escalated", "Riley Host"),
                                    ("Escalated", "Resolved", "Pat Owner")])


if __name__ == "__main__":
    unittest.main()
