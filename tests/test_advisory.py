"""NFR-07: the advisory service only suggests; a person accepts or rejects (CP5)."""
import unittest

from cashtrack import InvalidTransition

from support import DAY, RestaurantTestCase


def snapshot(app):
    """Everything the advisor must never change by itself."""
    tables = ("transactions", "transaction_versions", "receipts", "reconciliations", "orders")
    return {t: [tuple(r) for r in app.ctx.conn.execute(f"SELECT * FROM {t} ORDER BY id")] for t in tables}


class NFR07AdvisoryOnly(RestaurantTestCase):
    def test_hundred_transactions_no_record_changes_from_advice_alone(self):
        slip_ids = []
        for i in range(100):
            self.clock.advance(minutes=3)
            if i % 25 == 0:  # four decimal slips that staff clicked past
                order_id = self.serve(f"T{i % 6 + 1}")
                result = self.app.payments.record_payment(self.staff.sam, order_id, 17500, "cash",
                                                          acknowledge_warnings=True)
                slip_ids.append(result.transaction.id)
                self.app.floor.set_status(self.staff.sam, f"T{i % 6 + 1}", "needs_reset")
                self.app.floor.set_status(self.staff.host, f"T{i % 6 + 1}", "open")
            else:
                self.serve_and_pay(f"T{i % 6 + 1}")
        self.app.reconciliation.run(self.staff.gm, DAY)
        before = snapshot(self.app)

        advice = self.app.advisor.analyze(self.staff.gm, DAY)
        slips = [a for a in advice if a.kind == "decimal_slip"]
        self.assertEqual(sorted(a.proposal["transaction_id"] for a in slips), slip_ids)
        for a in advice:
            self.assertEqual(a.status, "suggested")
            self.assertTrue(0 <= a.confidence <= 1)
            self.assertRegex(a.confidence_label, r"^(high|medium|low) \(\d+%\)$")
        self.assertEqual(snapshot(self.app), before, "analysis must not change any record")

        for n, a in enumerate(slips):
            self.app.advisor.decide(self.staff.gm, a.id, accept=n % 2 == 0)
        self.assertEqual(snapshot(self.app), before, "accepting advice must not change any record")

        pending = self.app.corrections.pending(self.staff.owner)
        self.assertEqual(len(pending), 2)
        self.app.corrections.approve(self.staff.owner, pending[0].id)
        self.assertNotEqual(snapshot(self.app)["transactions"], before["transactions"],
                            "only the named approval changes the record")

    def test_analysis_is_repeatable_without_duplicates(self):
        order_id = self.serve("T1")
        self.app.payments.record_payment(self.staff.sam, order_id, 17500, "card", acknowledge_warnings=True)
        first = self.app.advisor.analyze(self.staff.gm, DAY)
        second = self.app.advisor.analyze(self.staff.gm, DAY)
        self.assertEqual([a.id for a in first], [a.id for a in second])

    def test_unpaid_check_is_suggested_for_follow_up(self):
        self.serve("T3")
        kinds = [a.kind for a in self.app.advisor.analyze(self.staff.gm, DAY)]
        self.assertIn("unpaid_check", kinds)

    def test_a_suggestion_is_decided_once(self):
        self.serve("T3")
        advice = self.app.advisor.analyze(self.staff.gm, DAY)[0]
        self.app.advisor.decide(self.staff.gm, advice.id, accept=False, note="Guest came back and paid.")
        with self.assertRaises(InvalidTransition):
            self.app.advisor.decide(self.staff.owner, advice.id, accept=True)


if __name__ == "__main__":
    unittest.main()
