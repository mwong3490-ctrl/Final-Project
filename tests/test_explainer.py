"""NFR-07 with the language-model step: Claude only explains findings; it never changes or decides anything.

No test calls the real API. A fake explainer and a fake API client stand in for Claude.
"""
import unittest
from types import SimpleNamespace

from cashtrack import CashTracker
from cashtrack.explainer import ClaudeExplainer, MODEL, is_safe

from support import DAY, RestaurantTestCase
from test_advisory import snapshot


class FakeExplainer:
    name = "fake-model"

    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def explain(self, kind, message, confidence):
        self.calls.append((kind, message, confidence))
        if self.error:
            raise self.error
        return self.reply(message) if callable(self.reply) else self.reply


class ExplainerTestCase(RestaurantTestCase):
    def use(self, explainer):
        self.app.advisor.explainer = explainer

    def slip(self):
        """A $175.00 payment on a $17.50 check: the decimal-slip rule will flag it."""
        order_id = self.serve("T1")
        return self.app.payments.record_payment(self.staff.sam, order_id, 17500, "cash",
                                                acknowledge_warnings=True).transaction.id


class NFR07ExplanationIsAdviceOnly(ExplainerTestCase):
    def test_explanation_is_stored_next_to_the_finding_and_changes_no_record(self):
        txn_id = self.slip()
        self.use(FakeExplainer(lambda m: "The payment looks ten times too big. Check the receipt for $17.50."))
        before = snapshot(self.app)
        slip = next(a for a in self.app.advisor.analyze(self.staff.gm, DAY) if a.kind == "decimal_slip")
        self.assertIn("missed decimal point", slip.message, "the rule's finding is kept as written")
        self.assertIn("ten times too big", slip.explanation)
        self.assertEqual(slip.explained_by, "fake-model")
        self.assertEqual(slip.status, "suggested")
        self.assertEqual(snapshot(self.app), before, "explaining must not change any record")

        accepted = self.app.advisor.decide(self.staff.gm, slip.id, accept=True)
        self.assertEqual(snapshot(self.app), before, "accepting must not change any record")
        self.assertEqual(self.app.payments.get(self.staff.gm, txn_id).amount_cents, 17500)
        self.assertIsNotNone(accepted.correction_id, "accepting only opens a correction for CP4")

    def test_explanation_with_an_invented_number_is_dropped(self):
        self.slip()
        self.use(FakeExplainer(lambda m: "Someone lost $500 tonight."))
        slip = next(a for a in self.app.advisor.analyze(self.staff.gm, DAY) if a.kind == "decimal_slip")
        self.assertIsNone(slip.explanation)
        self.assertIsNone(slip.explained_by)

    def test_model_failure_falls_back_to_the_rule_message(self):
        self.slip()
        self.use(FakeExplainer(error=ConnectionError("no network")))
        advice = self.app.advisor.analyze(self.staff.gm, DAY)
        self.assertTrue(advice)
        self.assertTrue(all(a.explanation is None and a.message for a in advice))

    def test_only_the_finding_text_is_sent(self):
        self.slip()
        fake = FakeExplainer("Check it.")
        self.use(fake)
        self.app.advisor.analyze(self.staff.gm, DAY)
        sent = " ".join(message for _, message, _ in fake.calls)
        for name in ("Sam", "Dana", "Morgan", "Riley", "Pat"):
            self.assertNotIn(name, sent, "no staff names go to the model")

    def test_each_finding_is_explained_once(self):
        self.slip()
        fake = FakeExplainer("Check it.")
        self.use(fake)
        self.app.advisor.analyze(self.staff.gm, DAY)
        calls = len(fake.calls)
        self.app.advisor.analyze(self.staff.gm, DAY)
        self.assertEqual(len(fake.calls), calls, "running the analysis again does not call the model again")

    def test_without_a_model_the_advisor_works_as_before(self):
        self.slip()
        self.use(None)
        advice = self.app.advisor.analyze(self.staff.gm, DAY)
        self.assertIn("decimal_slip", [a.kind for a in advice])
        self.assertTrue(all(a.explanation is None for a in advice))


def fake_response(text, stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)])


class FakeClient:
    def __init__(self, response=None, error=None):
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.response, self.error = response, error

    def _create(self, **request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return self.response


FINDING = ("Table T4: a payment of $252.50 was recorded for a $25.25 check. This looks like a missed decimal "
           "point. Suggested fix: change it to $25.25.")


class ClaudeExplainerRequest(unittest.TestCase):
    def test_request_shape(self):
        client = FakeClient(fake_response("The $252.50 entry is probably $25.25 typed wrong. Check the T4 receipt."))
        text = ClaudeExplainer(client).explain("decimal_slip", FINDING, 0.9)
        self.assertIn("$25.25", text)
        request = client.requests[0]
        self.assertEqual(request["model"], MODEL)
        self.assertEqual(request["fallbacks"], "default")
        self.assertIn("server-side-fallback-2026-07-01", request["betas"])
        self.assertIn(FINDING, request["messages"][0]["content"])
        self.assertIn("Do not guess who caused a problem", request["system"])

    def test_refusal_and_errors_return_nothing(self):
        self.assertIsNone(ClaudeExplainer(FakeClient(fake_response("", "refusal"))).explain("x", FINDING, 0.5))
        self.assertIsNone(ClaudeExplainer(FakeClient(error=RuntimeError("down"))).explain("x", FINDING, 0.5))

    def test_invented_numbers_are_rejected(self):
        client = FakeClient(fake_response("About 10 times too much; $227.25 extra."))
        self.assertIsNone(ClaudeExplainer(client).explain("decimal_slip", FINDING, 0.9))

    def test_safety_check(self):
        self.assertTrue(is_safe("Check the $25.25 bill at T4.", FINDING))
        self.assertFalse(is_safe("", FINDING))
        self.assertFalse(is_safe("x" * 601, FINDING))
        self.assertFalse(is_safe("Short by $99.", FINDING))


class DefaultIsOff(unittest.TestCase):
    def test_no_model_unless_turned_on(self):
        with CashTracker(":memory:") as app:
            self.assertIsNone(app.advisor.explainer)


if __name__ == "__main__":
    unittest.main()
