"""The browser prototype: each screen calls the same services, so the same controls hold through the web layer."""
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from cashtrack import CashTracker
from cashtrack.web import PrototypeClock, WebApp, seed


class Browser:
    """Drives WebApp.handle directly (no sockets), keeping one sign-in cookie and following redirects."""

    def __init__(self, app: WebApp):
        self.app, self.cookie = app, None

    def request(self, method: str, path: str, form: dict | None = None):
        url = urlsplit(path)
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        res = self.app.handle(method, url.path, query, {k: str(v) for k, v in (form or {}).items()}, self.cookie)
        if "Set-Cookie" in res.headers:
            m = re.match(r"sid=([^;]*)", res.headers["Set-Cookie"])
            self.cookie = m.group(1) or None
        if res.status == 303:
            return self.request("GET", res.headers["Location"])
        return res

    def get(self, path):
        return self.request("GET", path).body

    def post(self, path, **form):
        return self.request("POST", path, form).body

    def login(self, user, pin):
        return self.post("/login", username=user, pin=pin)


class WebPrototype(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clock = PrototypeClock()
        cls.tracker = CashTracker(":memory:", clock=cls.clock, pin_iterations=20_000)
        seed(cls.tracker, cls.clock)
        cls.app = WebApp(cls.tracker)

    @classmethod
    def tearDownClass(cls):
        cls.tracker.close()

    def browser(self, user, pin):
        b = Browser(self.app)
        b.login(user, pin)
        return b

    def test_sign_in_is_required_and_wrong_pins_are_refused(self):
        b = Browser(self.app)
        self.assertIn("Sign in", b.get("/floor"))
        self.assertIn("Unknown username or wrong PIN", b.login("host", "9999"))
        self.assertIn("Floor", b.login("host", "2222"))

    def test_seed_gives_every_screen_data(self):
        owner = self.browser("owner", "4321")
        self.assertIn("Garcia", owner.get("/floor"))
        report = owner.get("/report")
        self.assertIn("Cash position", report)
        self.assertIn("$15.00 short", report)

    def test_a_mistyped_payment_is_held_until_someone_confirms_it_and_then_corrected_by_two_people(self):
        host, dana = self.browser("host", "2222"), self.browser("dana", "4444")
        host.post("/seat", table="T5", server="dana", waitlist_id="", party_name="Web walk-in", party_size="2")
        self.assertIn("Web walk-in", host.get("/floor/board"))  # REQ-06: the board shows it at once

        dana.post("/order/open", table="T5", back="/table?id=T5")
        bill = self.tracker.orders.current_order(self.tracker.access.login("dana", "4444"), "T5")
        dana.post("/order/item", order_id=bill.order_id, table="T5", description="Pasta", quantity="1",
                  unit="16.75", back="/table?id=T5")
        dana.post("/order/item", order_id=bill.order_id, table="T5", description="Dessert", quantity="1",
                  unit="8.50", back="/table?id=T5")
        self.assertIn("Bill presented: $25.25", dana.post("/order/bill", order_id=bill.order_id, table="T5",
                                                          back="/table?id=T5"))

        # CP2 through the web: no method is blocked, a typo needs confirmation, nothing saved until then.
        page = dana.post("/pay", order_id=bill.order_id, table="T5", amount="25.25", method="", tip="",
                         back="/table?id=T5")
        self.assertIn("Choose how the guest paid", page)
        page = dana.post("/pay", order_id=bill.order_id, table="T5", amount="252.50", method="cash", tip="",
                         back="/table?id=T5")
        self.assertIn("$227.25 more than the $25.25 still owed", page)
        self.assertIn("save 252.50 anyway", page)
        dana_s = self.tracker.access.login("dana", "4444")
        self.assertEqual(self.tracker.orders.bill(dana_s, bill.order_id).paid_cents, 0)
        page = dana.post("/pay", order_id=bill.order_id, table="T5", amount="252.50", method="cash", tip="",
                         ack="1", back="/table?id=T5")
        self.assertIn("Payment saved. Receipt:", page)
        txn = [t for t in self.tracker.payments.list(dana_s) if t.order_id == bill.order_id][0]

        # CP4: the GM asks for the fix and cannot approve it; the owner can.
        gm, owner = self.browser("gm", "1111"), self.browser("owner", "4321")
        page = gm.post("/correction/request", txn=txn.id, field="amount_cents", value="25.25",
                       reason="Missed decimal point", back="/payments")
        self.assertIn("A second person must approve it", page)
        cid = self.tracker.corrections.pending(self.tracker.access.login("gm", "1111"))[-1].id
        page = gm.post("/correction/decide", id=cid, decision="approve", note="")
        self.assertIn("someone other than the person who requested it", page)
        self.assertIn("approved", owner.post("/correction/decide", id=cid, decision="approve", note="Checked"))
        self.assertEqual(self.tracker.payments.get(dana_s, txn.id).amount_cents, 2525)

    def test_servers_cannot_reach_manager_screens_and_the_refusal_is_logged(self):
        sam = self.browser("sam", "3333")
        page = sam.get("/report")
        self.assertIn("Server accounts cannot view cash-flow reports", page)
        self.assertNotIn('href="/report"', page)  # and the menu never offered it
        owner_s = self.tracker.access.login("owner", "4321")
        reasons = [a.after["reason"] for a in self.tracker.reports.audit_trail(owner_s, action="access_denied")]
        self.assertTrue(any("view cash-flow reports" in r for r in reasons))

    def test_close_of_day_escalates_a_short_drawer_until_a_named_person_resolves_it(self):
        host, gm = self.browser("host", "2222"), self.browser("gm", "1111")
        day = self.tracker.ctx.today()
        host.post("/close/count", day=day, float="200.00", counted="0.00", back=f"/close?date={day}")
        page = gm.post("/close/run", day=day, back=f"/close?date={day}")
        self.assertIn("Escalated", page)
        self.assertIn(day, host.get("/close"))  # REQ-05: the receptionist sees the queue too
        self.assertIn("Explain what was found", gm.post("/close/decide", day=day, action="resolve", note="",
                                                        back=f"/close?date={day}"))
        page = gm.post("/close/decide", day=day, action="resolve", note="Test count; drawer was not counted.",
                       back=f"/close?date={day}")
        self.assertIn("is now Resolved", page)

    def test_advice_is_only_advice(self):
        gm = self.browser("gm", "1111")
        page = gm.post("/advice/analyze", day=self.tracker.ctx.today())
        self.assertIn("suggestion(s)", page)
        self.assertIn("confidence", gm.get("/advice"))

    def test_malformed_forms_get_a_message_not_a_crash(self):
        gm = self.browser("gm", "1111")
        self.assertIn("That form was incomplete", gm.post("/correction/decide", decision="approve"))
        self.assertIn("is not a dollar amount", gm.post("/outflow", category="vendor", amount="lots",
                                                        description="x", back="/report"))


if __name__ == "__main__":
    unittest.main()
