"""REQ-01, REQ-02, REQ-03 and NFR-03: payment capture, digital receipts, input validation, traceability."""
import sqlite3
import unittest

from cashtrack import Channel, PaymentMethod, ValidationError

from support import DAY, RestaurantTestCase


class REQ01AcceptsAllPaymentTypes(RestaurantTestCase):
    def test_each_payment_type_is_recorded_with_amount_method_and_timestamp(self):
        for n, method in enumerate(PaymentMethod, start=1):
            order_id = self.serve(f"T{n}")
            self.clock.advance(minutes=7)
            result = self.app.payments.record_payment(self.staff.sam, order_id, 1750, method)
            txn = result.transaction
            self.assertEqual((txn.amount_cents, txn.method), (1750, method))
            self.assertEqual(txn.created_at, self.clock().isoformat(timespec="seconds"))
        self.assertEqual(len(self.app.payments.list(self.staff.gm, DAY)), 4)

    def test_receptionist_can_also_log_a_payment(self):
        order_id = self.serve("T1")
        self.app.payments.record_payment(self.staff.host, order_id, 1750, "cash")
        self.assertEqual(self.app.orders.bill(self.staff.sam, order_id).status, "paid")


class REQ02DigitalReceipts(RestaurantTestCase):
    def test_fifty_receipts_each_have_a_searchable_digital_record(self):
        txn_ids = []
        for i in range(50):
            self.clock.advance(minutes=5)
            price = 1000 + i * 25
            txn_ids.append(self.serve_and_pay(f"T{i % 6 + 1}", items=(("Meal", 1, price),)))
        receipts = self.app.payments.find_receipts(self.staff.gm, business_date=DAY)
        self.assertEqual(sorted(r.transaction_id for r in receipts), sorted(txn_ids))
        self.assertEqual(len(self.app.payments.find_receipts(self.staff.gm, table_id="T3")), 8)
        by_amount = self.app.payments.find_receipts(self.staff.gm, amount_cents=1000 + 7 * 25)
        self.assertEqual(len(by_amount), 1)
        self.assertIn("Table T2", by_amount[0].body)

    def test_issued_receipts_cannot_be_altered_or_deleted(self):
        self.serve_and_pay("T1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.ctx.conn.execute("UPDATE receipts SET amount_cents = 1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.ctx.conn.execute("DELETE FROM receipts")


class REQ03ValidationAtPointOfInput(RestaurantTestCase):
    def setUp(self):
        super().setUp()
        self.order_id = self.serve("T1")  # $17.50 check

    def assert_blocked(self, code, **payment):
        args = {"amount_cents": 1750, "method": "card", **payment}
        with self.assertRaises(ValidationError) as ctx:
            self.app.payments.record_payment(self.staff.sam, self.order_id, **args)
        self.assertIn(code, [i.code for i in ctx.exception.issues])
        self.assertEqual(self.raw("SELECT * FROM transactions"), [], "nothing may be saved")
        return ctx.exception

    def test_missing_payment_method_is_an_error(self):
        exc = self.assert_blocked("missing_method", method=None)
        self.assertFalse(exc.needs_acknowledgement_only)

    def test_mismatched_total_warns_before_saving(self):
        exc = self.assert_blocked("overpayment", amount_cents=17500)
        self.assertTrue(exc.needs_acknowledgement_only)

    def test_acknowledged_warning_saves_and_is_logged(self):
        result = self.app.payments.record_payment(self.staff.sam, self.order_id, 1000, "card",
                                                  acknowledge_warnings=True)
        self.assertEqual([w.code for w in result.acknowledged_warnings], ["partial_payment"])
        self.assertEqual(result.balance_remaining_cents, 750)
        entry = self.app.reports.audit_trail(self.staff.gm, "transaction", result.transaction.id)[0]
        self.assertEqual(entry.after["acknowledged_warnings"], ["partial_payment"])

    def test_duplicate_entry_is_flagged(self):
        self.app.payments.record_payment(self.staff.sam, self.order_id, 500, "cash", acknowledge_warnings=True)
        self.clock.advance(minutes=2)
        issues = self.app.payments.validate(self.staff.sam, self.order_id, 500, "cash")
        self.assertIn("possible_duplicate", [i.code for i in issues])

    def test_payment_before_bill_is_presented_is_blocked(self):
        self.app.floor.seat_party(self.staff.host, "T2", "sam", party_name="X", party_size=1)
        order_id = self.app.orders.open_order(self.staff.sam, "T2")
        self.app.orders.add_item(self.staff.sam, order_id, "Soda", 1, 300)
        issues = self.app.payments.validate(self.staff.sam, order_id, 300, "cash")
        self.assertEqual([i.code for i in issues], ["bill_not_presented"])

    def test_paying_a_fully_paid_check_is_blocked(self):
        self.app.payments.record_payment(self.staff.sam, self.order_id, 1750, "card")
        with self.assertRaises(ValidationError) as ctx:
            self.app.payments.record_payment(self.staff.sam, self.order_id, 1750, "card", acknowledge_warnings=True)
        self.assertEqual(ctx.exception.issues[0].code, "already_paid")


class NFR03SourceTraceability(RestaurantTestCase):
    def test_fifty_transactions_carry_source_channel_and_entering_staff(self):
        channels = list(Channel)
        for i in range(50):
            server = self.staff.sam if i % 2 else self.staff.dana
            self.serve_and_pay(f"T{i % 6 + 1}", server=server, channel=channels[i % len(channels)].value)
        txns = self.app.payments.list(self.staff.gm, DAY)
        self.assertEqual(len(txns), 50)
        for i, txn in enumerate(txns):
            self.assertEqual(txn.channel, channels[i % len(channels)])
            self.assertEqual(txn.entered_by, "Sam Server" if i % 2 else "Dana Server")


if __name__ == "__main__":
    unittest.main()
