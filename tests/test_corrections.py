"""REQ-09, REQ-10 and NFR-08: human-approved corrections and the audit trail."""
import sqlite3
import unittest

from cashtrack import InvalidTransition, PermissionDenied

from support import RestaurantTestCase


class CorrectionTestCase(RestaurantTestCase):
    def setUp(self):
        super().setUp()
        self.txn_id = self.serve_and_pay("T1", method="cash")  # $17.50
        self.clock.advance(minutes=30)


class REQ09HumanIsFinalApprover(CorrectionTestCase):
    def test_direct_database_edit_without_approval_is_blocked(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.ctx.conn.execute("UPDATE transactions SET amount_cents = 1 WHERE id = ?", (self.txn_id,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.ctx.conn.execute("DELETE FROM transactions")

    def test_request_alone_changes_nothing(self):
        self.app.corrections.request(self.staff.sam, self.txn_id, "method", "card", "Guest paid by card.")
        self.assertEqual(self.app.payments.get(self.staff.gm, self.txn_id).method.value, "cash")

    def test_requester_cannot_approve_their_own_correction(self):
        cid = self.app.corrections.request(self.staff.gm, self.txn_id, "amount_cents", 1500, "Discount missed.")
        with self.assertRaises(PermissionDenied):
            self.app.corrections.approve(self.staff.gm, cid)
        self.assertEqual(self.app.payments.get(self.staff.gm, self.txn_id).amount_cents, 1750)

    def test_servers_and_receptionists_cannot_approve(self):
        cid = self.app.corrections.request(self.staff.sam, self.txn_id, "tip_cents", 300, "Tip left off.")
        for who in (self.staff.dana, self.staff.host):
            with self.assertRaises(PermissionDenied):
                self.app.corrections.approve(who, cid)

    def test_approval_applies_change_and_keeps_old_version(self):
        cid = self.app.corrections.request(self.staff.sam, self.txn_id, "method", "card", "Guest paid by card.")
        self.app.corrections.approve(self.staff.gm, cid, "Matches card slip.")
        txn = self.app.payments.get(self.staff.gm, self.txn_id)
        self.assertEqual((txn.method.value, txn.version), ("card", 2))
        versions = self.app.payments.versions(self.staff.gm, self.txn_id)
        self.assertEqual([v["method"] for v in versions], ["cash", "card"])

    def test_decided_correction_cannot_be_decided_again(self):
        cid = self.app.corrections.request(self.staff.sam, self.txn_id, "tip_cents", 300, "Tip left off.")
        self.app.corrections.reject(self.staff.gm, cid, "No tip on the slip.")
        with self.assertRaises(InvalidTransition):
            self.app.corrections.approve(self.staff.owner, cid)


class REQ10AuditTrail(CorrectionTestCase):
    def test_edit_produces_log_entry_with_prior_value_new_value_editor_and_time(self):
        cid = self.app.corrections.request(self.staff.sam, self.txn_id, "amount_cents", 1575, "Wrong total keyed.")
        self.app.corrections.approve(self.staff.owner, cid)
        entry = self.app.reports.audit_trail(self.staff.owner, "transaction", self.txn_id, "correction_approved")[0]
        self.assertEqual(entry.before["amount_cents"], 1750)
        self.assertEqual(entry.after["amount_cents"], 1575)
        self.assertEqual(entry.actor, "Pat Owner")
        self.assertEqual(entry.at, self.clock().isoformat(timespec="seconds"))

    def test_audit_log_cannot_be_altered_or_deleted(self):
        for sql in ("UPDATE audit_log SET actor_id = NULL", "DELETE FROM audit_log"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.app.ctx.conn.execute(sql)

    def test_version_history_cannot_be_altered(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.app.ctx.conn.execute("UPDATE transaction_versions SET amount_cents = 1")


class NFR08NamedApproverOnEveryCorrection(CorrectionTestCase):
    def test_every_finalized_correction_has_a_named_approver(self):
        more = [self.serve_and_pay(f"T{n}") for n in range(2, 6)]
        for i, txn in enumerate([self.txn_id] + more):
            cid = self.app.corrections.request(self.staff.host, txn, "tip_cents", 100 + i, "Tip adjustment.")
            self.app.corrections.approve(self.staff.gm if i % 2 else self.staff.owner, cid)
        rows = self.raw("SELECT c.status, c.decided_by, u.display_name FROM corrections c"
                        " LEFT JOIN users u ON u.id = c.decided_by")
        self.assertEqual(len(rows), 5)
        for status, decided_by, name in rows:
            self.assertEqual(status, "approved")
            self.assertIsNotNone(decided_by)
            self.assertIn(name, ("Morgan GM", "Pat Owner"))


if __name__ == "__main__":
    unittest.main()
