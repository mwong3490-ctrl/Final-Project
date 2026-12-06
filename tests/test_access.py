"""NFR-01 (privacy through role-based sign-in) and the parts of NFR-02 the prototype covers."""
import unittest

from cashtrack import AuthenticationError, PermissionDenied, Role, ValidationError

from support import DAY, RestaurantTestCase


class NFR01RoleBasedAccess(RestaurantTestCase):
    def setUp(self):
        super().setUp()
        self.dana_txn = self.serve_and_pay("T1", server=self.staff.dana)
        self.sam_txn = self.serve_and_pay("T2", server=self.staff.sam)

    def unauthorized_attempts(self):
        s = self.staff
        app = self.app
        return [
            lambda: app.payments.get(s.sam, self.dana_txn),                      # another server's payment
            lambda: app.payments.versions(s.sam, self.dana_txn),
            lambda: app.payments.find_receipts(s.sam, business_date=DAY),
            lambda: app.reconciliation.run(s.sam, DAY),
            lambda: app.reconciliation.run(s.host, DAY),
            lambda: app.reports.cash_flow(s.host, DAY, DAY),
            lambda: app.reports.audit_trail(s.dana),
            lambda: app.reports.record_outflow(s.host, "other", 100, "x"),
            lambda: app.access.create_user(s.host, "eve", "Eve", Role.OWNER, "1234"),
            lambda: app.floor.add_to_waitlist(s.sam, "Party", 2),
            lambda: app.advisor.analyze(s.host, DAY),
            lambda: app.corrections.request(s.sam, self.dana_txn, "tip_cents", 100, "x"),
        ]

    def test_every_unauthorized_attempt_is_blocked_and_logged(self):
        attempts = self.unauthorized_attempts()
        for attempt in attempts:
            with self.assertRaises(PermissionDenied):
                attempt()
        denials = self.app.reports.audit_trail(self.staff.owner, action="access_denied")
        self.assertEqual(len(denials), len(attempts))

    def test_servers_only_see_their_own_payments(self):
        self.assertEqual([t.id for t in self.app.payments.list(self.staff.sam, DAY)], [self.sam_txn])
        self.assertEqual(len(self.app.payments.list(self.staff.host, DAY)), 2)

    def test_guest_contact_details_are_hidden_from_servers(self):
        self.app.floor.add_to_waitlist(self.staff.host, "Garcia", 4, "phone", contact="555-0142")
        self.assertEqual(self.app.floor.waitlist(self.staff.host)[0].contact, "555-0142")
        self.assertIsNone(self.app.floor.waitlist(self.staff.sam)[0].contact)
        logged = self.app.reports.audit_trail(self.staff.owner, "waitlist")
        self.assertNotIn("555-0142", str([e.after for e in logged]))


class SignIn(RestaurantTestCase):
    def test_wrong_pin_is_refused_and_logged(self):
        with self.assertRaises(AuthenticationError):
            self.app.access.login("sam", "0000")
        self.assertEqual(len(self.app.reports.audit_trail(self.staff.owner, action="login_failed")), 1)

    def test_pins_are_stored_as_salted_hashes(self):
        for pin_hash, salt in self.raw("SELECT pin_hash, pin_salt FROM users"):
            self.assertEqual(len(pin_hash), 32)
            self.assertEqual(len(salt), 16)
        self.assertNotIn(b"3333", b"".join(r[0] for r in self.raw("SELECT pin_hash FROM users")))

    def test_short_pins_are_rejected(self):
        with self.assertRaises(ValidationError):
            self.app.access.create_user(self.staff.owner, "new", "New", Role.SERVER, "12")

    def test_bootstrap_only_works_once(self):
        with self.assertRaises(PermissionDenied):
            self.app.access.bootstrap_owner("intruder", "Intruder", "1234")


if __name__ == "__main__":
    unittest.main()
