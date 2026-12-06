"""Fixes from the weak-point review: PIN lockout, the business-day cutoff, safe redirects, and what the
database triggers do (and do not) protect against."""
import sqlite3
import unittest
from datetime import datetime

from cashtrack import AuthenticationError
from cashtrack.access import LOCKOUT, MAX_FAILED_LOGINS
from cashtrack.context import business_date
from cashtrack.web import WebApp, safe_path

from support import DAY, FakeClock, RestaurantTestCase


class PinLockout(RestaurantTestCase):
    def wrong(self, times, user="sam"):
        for _ in range(times):
            with self.assertRaises(AuthenticationError):
                self.app.access.login(user, "0000")

    def test_too_many_wrong_pins_lock_the_account_even_against_the_right_pin(self):
        self.wrong(MAX_FAILED_LOGINS)
        with self.assertRaisesRegex(AuthenticationError, "Too many wrong PINs"):
            self.app.access.login("sam", "3333")
        self.app.access.login("dana", "4444")  # other accounts are unaffected
        locked = self.app.reports.audit_trail(self.staff.owner, action="login_locked")
        self.assertEqual([a.entity_id for a in locked], ["sam"])

    def test_the_lock_lifts_after_the_lockout_period(self):
        self.wrong(MAX_FAILED_LOGINS)
        self.clock.advance(seconds=LOCKOUT.total_seconds() - 60)
        with self.assertRaises(AuthenticationError):
            self.app.access.login("sam", "3333")
        self.clock.advance(minutes=2)
        self.assertEqual(self.app.access.login("sam", "3333").username, "sam")

    def test_a_successful_sign_in_resets_the_count(self):
        self.wrong(MAX_FAILED_LOGINS - 1)
        self.app.access.login("sam", "3333")
        self.wrong(MAX_FAILED_LOGINS - 1)
        self.assertEqual(self.app.access.login("sam", "3333").username, "sam")

    def test_guessing_unknown_usernames_also_gets_locked(self):
        self.wrong(MAX_FAILED_LOGINS, user="nobody")
        with self.assertRaisesRegex(AuthenticationError, "Too many wrong PINs"):
            self.app.access.login("nobody", "0000")


class BusinessDayCutoff(unittest.TestCase):
    def test_the_business_day_runs_until_four_in_the_morning(self):
        self.assertEqual(business_date(datetime(2026, 12, 5, 3, 59)).isoformat(), DAY)
        self.assertEqual(business_date(datetime(2026, 12, 5, 4, 0)).isoformat(), "2026-12-05")
        self.assertEqual(business_date(datetime(2026, 12, 4, 11, 0)).isoformat(), DAY)


class LateNightClose(RestaurantTestCase):
    def test_a_count_after_midnight_belongs_to_the_night_it_closes(self):
        self.clock.current = datetime(2026, 12, 4, 22, 30)
        self.serve_and_pay("T1", method="cash")  # $17.50 cash
        self.clock.current = datetime(2026, 12, 5, 0, 30)
        self.app.reconciliation.record_drawer_count(self.staff.host, 20000, 20000 + 1750)
        recon = self.app.reconciliation.run(self.staff.gm)  # no date given: means the night of the 4th
        self.assertEqual(recon.business_date, DAY)
        self.assertEqual(recon.status.value, "Pending")  # balanced, not a false "over" escalation
        self.assertEqual(self.raw("SELECT business_date FROM cash_counts")[0][0], DAY)


class SafeRedirects(unittest.TestCase):
    def test_only_paths_on_this_site_are_followed(self):
        self.assertEqual(safe_path("/close?date=2026-12-04"), "/close?date=2026-12-04")
        for bad in ["https://evil.example", "//evil.example", "javascript:alert(1)", "/x\r\nSet-Cookie: a=b",
                    "/a\\b", "", None]:
            self.assertEqual(safe_path(bad), "/floor", bad)


class SafeRedirectsThroughTheWeb(RestaurantTestCase):
    def test_a_form_cannot_send_staff_to_another_site(self):
        web = WebApp(self.app)
        res = web.handle("POST", "/login", {}, {"username": "host", "pin": "2222"}, None)
        sid = res.headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        self.app.floor.seat_party(self.staff.host, "T1", "sam", party_name="Guest", party_size=2)
        res = web.handle("POST", "/table/status", {}, {"table": "T1", "status": "needs_reset",
                                                       "back": "/close"}, sid)
        self.assertEqual((res.status, res.headers["Location"]), (303, "/close"))  # a path here is followed
        res = web.handle("POST", "/table/status", {}, {"table": "T1", "status": "open",
                                                       "back": "https://evil.example/phish"}, sid)
        self.assertEqual((res.status, res.headers["Location"]), (303, "/floor"))  # another site is not


class TriggersStopCasualEditsOnly(RestaurantTestCase):
    """The triggers block a plain UPDATE/DELETE (an accident, or a quick edit with a database browser).
    They do not stop someone who has the file and drops the trigger first: see README, Known weak points."""

    def test_saved_payments_and_the_audit_log_refuse_plain_edits(self):
        txn = self.serve_and_pay("T1")
        with self.assertRaises(sqlite3.DatabaseError):
            self.app.ctx.conn.execute("UPDATE transactions SET amount_cents = 1 WHERE id = ?", (txn,))
        with self.assertRaises(sqlite3.DatabaseError):
            self.app.ctx.conn.execute("DELETE FROM audit_log")


if __name__ == "__main__":
    unittest.main()
