"""AI advisory service with CP5 accept/reject (NFR-07).

The advisor reads the records and makes suggestions, each with a confidence level. It never writes
to transactions, reconciliations or receipts. When a person accepts a suggestion that proposes a
fix, the advisor opens a correction request. That request still needs a second person's approval
(CP4) before anything changes.

The checks are anomaly rules and a statistical forecast, so every finding can be checked by hand.
An optional language model (explainer.py) then explains each finding in plain words. Its text is
stored next to the finding, never in place of it, and it is dropped if it adds a number. The advisor looks
for patterns in days and checks, not for a person to blame. It never names a staff member as the
likely cause of a shortage; that stays a conversation between people (see the design notes).
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import date, timedelta

from .access import AccessControl, Permission
from .context import Context
from .corrections import CorrectionService
from .explainer import Explainer, is_safe
from .errors import InvalidTransition, NotFound
from .models import Advice, Session
from .money import fmt

PATTERN_LOOKBACK_DAYS = 14
FORECAST_LOOKBACK_DAYS = 28


class AdvisoryService:
    def __init__(self, ctx: Context, access: AccessControl, corrections: CorrectionService,
                 tolerance_cents: int = 100, explainer: Explainer | None = None):
        self.ctx = ctx
        self.explainer = explainer
        self.access = access
        self.corrections = corrections
        self.tolerance_cents = tolerance_cents

    def analyze(self, session: Session, business_date: str | None = None) -> list[Advice]:
        """Look at one business day and store new suggestions. Running it again adds no duplicates."""
        self.access.require(session, Permission.REVIEW_ADVICE)
        day = business_date or self.ctx.today()
        found = self._decimal_slips(day) + self._unpaid_checks(day) + self._drawer_pattern(day) + self._forecast(day)
        with self.ctx.conn:
            for kind, target, message, confidence, proposal in found:
                cur = self.ctx.conn.execute(
                    "INSERT OR IGNORE INTO advice (business_date, kind, target, message, confidence, proposal_json,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (day, kind, target, message, confidence, json.dumps(proposal) if proposal else None,
                     self.ctx.stamp()))
                if cur.rowcount:
                    explanation, explained_by = self._explain(kind, message, confidence)
                    if explanation:
                        self.ctx.conn.execute("UPDATE advice SET explanation = ?, explained_by = ? WHERE id = ?",
                                              (explanation, explained_by, cur.lastrowid))
                    self.ctx.audit(session.user_id, "advice_suggested", "advice", cur.lastrowid,
                                   after={"kind": kind, "confidence": confidence, "explained_by": explained_by})
        ids = [r["id"] for r in self.ctx.conn.execute(
            "SELECT id FROM advice WHERE business_date = ? ORDER BY id", (day,))]
        return [self._get(i) for i in ids]

    def pending(self, session: Session) -> list[Advice]:
        self.access.require(session, Permission.REVIEW_ADVICE)
        return [self._get(r["id"]) for r in self.ctx.conn.execute(
            "SELECT id FROM advice WHERE status = 'suggested' ORDER BY id")]

    def decide(self, session: Session, advice_id: int, accept: bool, note: str = "") -> Advice:
        """CP5: a person accepts or rejects a suggestion."""
        self.access.require(session, Permission.REVIEW_ADVICE)
        row = self._row(advice_id)
        if row["status"] != "suggested":
            raise InvalidTransition(f"Suggestion #{advice_id} was already {row['status']}.")
        correction_id = None
        proposal = json.loads(row["proposal_json"]) if row["proposal_json"] else None
        if accept and proposal:
            correction_id = self.corrections.request(
                session, proposal["transaction_id"], proposal["field"], proposal["new_value"],
                reason=f"Accepted advisory suggestion #{advice_id}: {row['message']}")
        status = "accepted" if accept else "rejected"
        with self.ctx.conn:
            self.ctx.conn.execute(
                "UPDATE advice SET status = ?, decided_by = ?, decided_at = ?, note = ?, correction_id = ?"
                " WHERE id = ?", (status, session.user_id, self.ctx.stamp(), note.strip() or None,
                                  correction_id, advice_id))
            self.ctx.audit(session.user_id, f"advice_{status}", "advice", advice_id,
                           before={"status": "suggested"}, after={"status": status, "correction_id": correction_id})
        return self._get(advice_id)

    # -- checks: each returns (kind, target, message, confidence, proposal) tuples ------------
    def _decimal_slips(self, day: str) -> list[tuple]:
        """A payment exactly 10x or 100x its check is almost always a missed decimal point."""
        out = []
        for r in self.ctx.conn.execute(
                "SELECT t.id, t.amount_cents, o.total_cents, s.table_id FROM transactions t"
                " JOIN orders o ON o.id = t.order_id JOIN seatings s ON s.id = o.seating_id"
                " WHERE t.business_date = ? AND o.total_cents > 0"
                " AND t.amount_cents IN (o.total_cents * 10, o.total_cents * 100)", (day,)):
            out.append(("decimal_slip", f"transaction:{r['id']}",
                        f"Table {r['table_id']}: a payment of {fmt(r['amount_cents'])} was recorded for a "
                        f"{fmt(r['total_cents'])} check. This looks like a missed decimal point. "
                        f"Suggested fix: change it to {fmt(r['total_cents'])}.",
                        0.9, {"transaction_id": r["id"], "field": "amount_cents", "new_value": r["total_cents"]}))
        return out

    def _unpaid_checks(self, day: str) -> list[tuple]:
        out = []
        for r in self.ctx.conn.execute(
                "SELECT o.id, o.total_cents, s.table_id, COALESCE(SUM(t.amount_cents), 0) AS paid FROM orders o"
                " JOIN seatings s ON s.id = o.seating_id LEFT JOIN transactions t ON t.order_id = o.id"
                " WHERE o.business_date = ? AND o.status = 'billed' GROUP BY o.id", (day,)):
            owed = r["total_cents"] - r["paid"]
            out.append(("unpaid_check", f"order:{r['id']}",
                        f"Table {r['table_id']} (order #{r['id']}) still owes {fmt(owed)}. Either a payment was "
                        "never entered or the guests left without paying.", 0.6, None))
        return out

    def _drawer_pattern(self, day: str) -> list[tuple]:
        start = (date.fromisoformat(day) - timedelta(days=PATTERN_LOOKBACK_DAYS - 1)).isoformat()
        rows = self.ctx.conn.execute(
            "SELECT drawer_variance_cents AS v FROM reconciliations WHERE business_date BETWEEN ? AND ?"
            " AND drawer_variance_cents IS NOT NULL", (start, day)).fetchall()
        short = [r["v"] for r in rows if r["v"] < -self.tolerance_cents]
        if len(short) < 2:
            return []
        confidence = round(min(0.95, 0.4 + 0.15 * len(short)), 2)
        return [("drawer_pattern", "drawer",
                 f"The cash drawer came up short on {len(short)} of the last {len(rows)} counted days "
                 f"({fmt(-sum(short))} in total). Repeated shortages point to a process gap, such as change "
                 "counted back wrong or too many people using one drawer. Consider a mid-shift count.",
                 confidence, None)]

    def _forecast(self, day: str) -> list[tuple]:
        end = date.fromisoformat(day)
        start = end - timedelta(days=FORECAST_LOOKBACK_DAYS - 1)
        span = (start.isoformat(), day)
        inflow = dict(self.ctx.conn.execute(
            "SELECT business_date, SUM(amount_cents) FROM transactions WHERE business_date BETWEEN ? AND ?"
            " GROUP BY business_date", span).fetchall())
        outflow = dict(self.ctx.conn.execute(
            "SELECT business_date, SUM(amount_cents) FROM outflows WHERE business_date BETWEEN ? AND ?"
            " GROUP BY business_date", span).fetchall())
        open_days = sorted(set(inflow) | set(outflow))
        if len(open_days) < 3:
            return []
        nets = [inflow.get(d, 0) - outflow.get(d, 0) for d in open_days]
        mean, spread = statistics.mean(nets), statistics.pstdev(nets)
        week, swing = round(mean * 7), round(spread * 7 ** 0.5)
        confidence = 0.35 if len(nets) < 7 else 0.55 if len(nets) < 21 else 0.75
        return [("forecast", "next_7_days",
                 f"If the next 7 days look like the last {len(nets)} open days, expect cash to change by about "
                 f"{fmt(week)} (likely between {fmt(week - swing)} and {fmt(week + swing)}). Bills that are not "
                 "entered yet, such as rent, are not included.", confidence, None)]

    # -- helpers -----------------------------------------------------------------------------
    def _explain(self, kind: str, message: str, confidence: float) -> tuple[str | None, str | None]:
        """Ask the optional explainer for plain words. Any failure keeps the rule's message alone."""
        if self.explainer is None:
            return None, None
        try:
            text = self.explainer.explain(kind, message, confidence)
        except Exception:
            return None, None
        if not text or not is_safe(text, message):
            return None, None
        return text.strip(), self.explainer.name

    def _row(self, advice_id: int) -> sqlite3.Row:
        row = self.ctx.conn.execute("SELECT * FROM advice WHERE id = ?", (advice_id,)).fetchone()
        if row is None:
            raise NotFound(f"There is no suggestion #{advice_id}.")
        return row

    def _get(self, advice_id: int) -> Advice:
        r = self._row(advice_id)
        return Advice(r["id"], r["business_date"], r["kind"], r["message"], r["confidence"], r["status"],
                      json.loads(r["proposal_json"]) if r["proposal_json"] else None,
                      self.access.display_name(r["decided_by"]), r["note"], r["correction_id"],
                      r["explanation"], r["explained_by"])
