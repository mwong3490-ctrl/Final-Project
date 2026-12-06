"""Daily reconciliation, CP3 human review and the escalation queue (REQ-04, REQ-05, NFR-04).

The engine compares two things for a business day:

1. Checks billed (expected revenue from the POS) against payments recorded.
2. The counted cash drawer against starting cash plus the cash payments recorded.

If either gap is larger than the tolerance, the day goes to the escalation queue. The system can
escalate a day, but it never marks one Reviewed or Resolved: only a named person can do that.
"""
from __future__ import annotations

import json
import sqlite3

from .access import AccessControl, Permission
from .context import Context
from .errors import InvalidTransition, NotFound, ValidationError, error
from .models import FINAL_STATUSES, Reconciliation, ReviewStatus, Session
from .money import fmt

DEFAULT_TOLERANCE_CENTS = 100  # $1.00

_TRANSITIONS = {
    ReviewStatus.PENDING: {ReviewStatus.REVIEWED, ReviewStatus.ESCALATED},
    ReviewStatus.ESCALATED: {ReviewStatus.RESOLVED},
}


class ReconciliationService:
    def __init__(self, ctx: Context, access: AccessControl, tolerance_cents: int = DEFAULT_TOLERANCE_CENTS):
        self.ctx = ctx
        self.access = access
        self.tolerance_cents = tolerance_cents

    def record_drawer_count(self, session: Session, opening_float_cents: int, counted_cents: int,
                            business_date: str | None = None) -> int:
        """A person counts the drawer at close. The latest count for the day is the one used."""
        self.access.require(session, Permission.COUNT_DRAWER)
        if min(opening_float_cents, counted_cents) < 0:
            raise ValidationError([error("invalid_count", "Cash amounts cannot be negative.")])
        day = business_date or self.ctx.today()
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO cash_counts (business_date, opening_float_cents, counted_cents, counted_by, counted_at)"
                " VALUES (?, ?, ?, ?, ?)", (day, opening_float_cents, counted_cents, session.user_id, self.ctx.stamp()))
            self.ctx.audit(session.user_id, "drawer_counted", "cash_count", cur.lastrowid,
                           after={"business_date": day, "opening_float_cents": opening_float_cents,
                                  "counted_cents": counted_cents})
        return cur.lastrowid

    def run(self, session: Session, business_date: str | None = None) -> Reconciliation:
        self.access.require(session, Permission.RUN_RECONCILIATION)
        day = business_date or self.ctx.today()
        figures, out_of_tolerance = self._compute(day)
        existing = self._row(day, required=False)
        old = ReviewStatus(existing["status"]) if existing else None
        if old in FINAL_STATUSES:
            raise InvalidTransition(f"{day} was already closed as {old.value}; it cannot be re-run.")
        # Once escalated, a day stays escalated until a person resolves it, even if the numbers now match.
        new = ReviewStatus.ESCALATED if (out_of_tolerance or old is ReviewStatus.ESCALATED) else ReviewStatus.PENDING
        cols = list(figures)
        with self.ctx.conn:
            if existing is None:
                self.ctx.conn.execute(
                    f"INSERT INTO reconciliations (business_date, {', '.join(cols)}, status, run_by, updated_at)"
                    f" VALUES (?, {', '.join('?' * len(cols))}, ?, ?, ?)",
                    (day, *figures.values(), new.value, session.user_id, self.ctx.stamp()))
            else:
                self.ctx.conn.execute(
                    f"UPDATE reconciliations SET {', '.join(c + ' = ?' for c in cols)}, status = ?, run_by = ?,"
                    " updated_at = ? WHERE business_date = ?",
                    (*figures.values(), new.value, session.user_id, self.ctx.stamp(), day))
            self.ctx.audit(session.user_id, "reconciliation_run", "reconciliation", day,
                           before={"status": old.value if old else None},
                           after={"status": new.value, "sales_variance_cents": figures["sales_variance_cents"],
                                  "drawer_variance_cents": figures["drawer_variance_cents"]})
        return self.get(session, day)

    # -- human decisions (CP3 / CP4) ---------------------------------------------------
    def review(self, session: Session, business_date: str, note: str = "") -> Reconciliation:
        """CP3: a manager confirms a balanced day."""
        self.access.require(session, Permission.RUN_RECONCILIATION)
        row = self._row(business_date)
        if row["counted_cash_cents"] is None:
            raise InvalidTransition("Count the cash drawer and run the reconciliation again before reviewing.")
        figures, _ = self._compute(business_date)
        if any(row[k] != v for k, v in figures.items() if k != "findings_json"):
            raise InvalidTransition("The numbers changed since this reconciliation was run. Run it again first.")
        return self._transition(session, business_date, ReviewStatus.REVIEWED, note)

    def escalate(self, session: Session, business_date: str, note: str) -> Reconciliation:
        """Send a day to the escalation queue by hand, even if it balances."""
        self.access.require(session, Permission.RUN_RECONCILIATION, Permission.COUNT_DRAWER)
        return self._transition(session, business_date, ReviewStatus.ESCALATED, note, note_required=True)

    def resolve(self, session: Session, business_date: str, note: str) -> Reconciliation:
        """CP4: a named manager or owner explains and closes an escalated day."""
        self.access.require(session, Permission.RESOLVE_ESCALATION)
        return self._transition(session, business_date, ReviewStatus.RESOLVED, note, note_required=True)

    def queue(self, session: Session) -> list[Reconciliation]:
        """REQ-05: escalated days, visible to the receptionist and the owner or manager."""
        self.access.require(session, Permission.VIEW_ESCALATIONS)
        days = [r["business_date"] for r in self.ctx.conn.execute(
            "SELECT business_date FROM reconciliations WHERE status = 'Escalated' ORDER BY business_date")]
        return [self._to_model(self._row(d)) for d in days]

    def get(self, session: Session, business_date: str) -> Reconciliation:
        self.access.require(session, Permission.RUN_RECONCILIATION, Permission.VIEW_ESCALATIONS)
        return self._to_model(self._row(business_date))

    # -- internals ---------------------------------------------------------------------
    def _transition(self, session, day, new: ReviewStatus, note: str, note_required=False) -> Reconciliation:
        row = self._row(day)
        old = ReviewStatus(row["status"])
        if new not in _TRANSITIONS.get(old, set()):
            raise InvalidTransition(f"{day} is {old.value}; it cannot be marked {new.value}.")
        note = (note or "").strip()
        if note_required and not note:
            raise ValidationError([error("missing_note", f"Explain what was found before marking it {new.value}.")])
        with self.ctx.conn:
            self.ctx.conn.execute(
                "UPDATE reconciliations SET status = ?, reviewed_by = ?, reviewed_at = ?, note = ?"
                " WHERE business_date = ?", (new.value, session.user_id, self.ctx.stamp(), note or None, day))
            self.ctx.audit(session.user_id, "reconciliation_status_changed", "reconciliation", day,
                           before={"status": old.value}, after={"status": new.value, "note": note or None})
        return self._to_model(self._row(day))

    def _compute(self, day: str) -> tuple[dict, bool]:
        q = lambda sql: self.ctx.conn.execute(sql, (day,)).fetchone()[0]  # noqa: E731
        tol = self.tolerance_cents
        expected = q("SELECT COALESCE(SUM(total_cents), 0) FROM orders"
                     " WHERE business_date = ? AND status IN ('billed', 'paid')")
        recorded = q("SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE business_date = ?")
        cash = q("SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE business_date = ? AND method = 'cash'")
        unbilled = q("SELECT COUNT(*) FROM orders o WHERE business_date = ? AND status = 'open'"
                     " AND EXISTS (SELECT 1 FROM order_items i WHERE i.order_id = o.id)")
        count = self.ctx.conn.execute(
            "SELECT * FROM cash_counts WHERE business_date = ? ORDER BY id DESC LIMIT 1", (day,)).fetchone()

        findings: list[str] = []
        flagged = False
        sales_var = recorded - expected
        if abs(sales_var) > tol:
            flagged = True
            if sales_var < 0:
                findings.append(f"Payments recorded are {fmt(-sales_var)} less than the checks billed. "
                                "Look for unpaid checks or payments that were never entered.")
            else:
                findings.append(f"Payments recorded are {fmt(sales_var)} more than the checks billed. "
                                "Look for a payment typed in wrong or entered twice.")
        elif sales_var:
            findings.append(f"Payments and checks differ by {fmt(abs(sales_var))}, within the {fmt(tol)} allowance.")
        else:
            findings.append("Every check billed has a matching payment.")
        if unbilled:
            flagged = True
            findings.append(f"{unbilled} order(s) had items entered but the bill was never presented.")

        drawer_var = None
        if count is None:
            findings.append("The cash drawer has not been counted for this day yet.")
        else:
            should_have = count["opening_float_cents"] + cash
            drawer_var = count["counted_cents"] - should_have
            detail = (f"expected {fmt(should_have)} (starting cash {fmt(count['opening_float_cents'])} plus "
                      f"{fmt(cash)} in cash payments), counted {fmt(count['counted_cents'])}")
            if abs(drawer_var) > tol:
                flagged = True
                findings.append(f"The cash drawer is {fmt(abs(drawer_var))} {'short' if drawer_var < 0 else 'over'}: "
                                f"{detail}.")
            else:
                findings.append(f"The cash drawer matches: {detail}.")

        figures = {
            "expected_sales_cents": expected,
            "recorded_payments_cents": recorded,
            "sales_variance_cents": sales_var,
            "cash_recorded_cents": cash,
            "opening_float_cents": count["opening_float_cents"] if count else None,
            "counted_cash_cents": count["counted_cents"] if count else None,
            "drawer_variance_cents": drawer_var,
            "findings_json": json.dumps(findings),
        }
        return figures, flagged

    def _row(self, day: str, required: bool = True) -> sqlite3.Row | None:
        row = self.ctx.conn.execute("SELECT * FROM reconciliations WHERE business_date = ?", (day,)).fetchone()
        if row is None and required:
            raise NotFound(f"No reconciliation has been run for {day}.")
        return row

    def _to_model(self, r: sqlite3.Row) -> Reconciliation:
        return Reconciliation(
            r["business_date"], r["expected_sales_cents"], r["recorded_payments_cents"], r["sales_variance_cents"],
            r["cash_recorded_cents"], r["opening_float_cents"], r["counted_cash_cents"], r["drawer_variance_cents"],
            json.loads(r["findings_json"]), ReviewStatus(r["status"]), r["updated_at"],
            self.access.display_name(r["reviewed_by"]), r["note"])
