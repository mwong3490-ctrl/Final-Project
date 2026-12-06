"""Cash-flow reports written in plain language for the owner (REQ-08, NFR-05), plus money paid out."""
from __future__ import annotations

from datetime import date

from .access import AccessControl, Permission
from .context import Context
from .errors import ValidationError, error
from .models import (FINAL_STATUSES, AuditEntry, CashFlowReport, DaySummary, OutflowCategory, PaymentMethod,
                     Session)
from .money import fmt

_STATUS_PHRASE = {
    "Pending": "waiting for a manager's review",
    "Escalated": "still being looked into",
    "Reviewed": "reviewed",
    "Resolved": "explained and signed off",
    "Not reconciled": "not reconciled yet",
}
_METHOD_LABEL = {"cash": "Cash", "card": "Card", "check": "Check", "epay": "E-pay"}


class ReportService:
    def __init__(self, ctx: Context, access: AccessControl):
        self.ctx = ctx
        self.access = access

    def record_outflow(self, session: Session, category: OutflowCategory | str, amount_cents: int,
                       description: str, business_date: str | None = None) -> int:
        """Money leaving the business: payroll, vendors, rent and so on."""
        self.access.require(session, Permission.RECORD_OUTFLOW)
        category = OutflowCategory(category)
        issues = []
        if not isinstance(amount_cents, int) or amount_cents <= 0:
            issues.append(error("invalid_amount", "The amount paid out must be more than $0.00."))
        if not (description or "").strip():
            issues.append(error("missing_description", "Say what the money was paid for."))
        if issues:
            raise ValidationError(issues)
        day = business_date or self.ctx.today()
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO outflows (business_date, category, amount_cents, description, entered_by, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (day, category.value, amount_cents, description.strip(), session.user_id, self.ctx.stamp()))
            self.ctx.audit(session.user_id, "outflow_recorded", "outflow", cur.lastrowid,
                           after={"business_date": day, "category": category.value, "amount_cents": amount_cents})
        return cur.lastrowid

    def cash_flow(self, session: Session, start: str, end: str) -> CashFlowReport:
        self.access.require(session, Permission.VIEW_REPORTS)
        if date.fromisoformat(start) > date.fromisoformat(end):
            raise ValidationError([error("bad_range", "The start date must be on or before the end date.")])
        conn, span = self.ctx.conn, (start, end)

        inflows = {m.value: 0 for m in PaymentMethod}
        tips = 0
        for r in conn.execute("SELECT method, SUM(amount_cents) AS amt, SUM(tip_cents) AS tip FROM transactions"
                              " WHERE business_date BETWEEN ? AND ? GROUP BY method", span):
            inflows[r["method"]] = r["amt"]
            tips += r["tip"]
        outflows = {c.value: 0 for c in OutflowCategory}
        for r in conn.execute("SELECT category, SUM(amount_cents) AS amt FROM outflows"
                              " WHERE business_date BETWEEN ? AND ? GROUP BY category", span):
            outflows[r["category"]] = r["amt"]

        day_in = dict(conn.execute("SELECT business_date, SUM(amount_cents) FROM transactions"
                                   " WHERE business_date BETWEEN ? AND ? GROUP BY business_date", span).fetchall())
        day_out = dict(conn.execute("SELECT business_date, SUM(amount_cents) FROM outflows"
                                    " WHERE business_date BETWEEN ? AND ? GROUP BY business_date", span).fetchall())
        recon = {r["business_date"]: r for r in conn.execute(
            "SELECT business_date, status, drawer_variance_cents FROM reconciliations"
            " WHERE business_date BETWEEN ? AND ?", span)}
        days = [
            DaySummary(d, day_in.get(d, 0), day_out.get(d, 0),
                       recon[d]["drawer_variance_cents"] if d in recon else None,
                       recon[d]["status"] if d in recon else "Not reconciled")
            for d in sorted(set(day_in) | set(day_out) | set(recon))
        ]
        sales_days = [d for d in days if d.inflow_cents or d.status != "Not reconciled"]
        # Days with only money paid out need no reconciliation; every day with sales must be signed off.
        final = bool(sales_days) and all(d.status in {s.value for s in FINAL_STATUSES} for d in sales_days)
        report = CashFlowReport(start, end, inflows, tips, outflows, days, "Final" if final else "Candidate")
        report.summary = _summarize(report, sales_days)
        return report

    def audit_trail(self, session: Session, entity: str | None = None, entity_id=None,
                    action: str | None = None) -> list[AuditEntry]:
        self.access.require(session, Permission.VIEW_AUDIT)
        return self.ctx.audit_entries(entity, entity_id, action)


def _nice(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d:%a} {d:%b} {d.day}"


def _summarize(report: CashFlowReport, sales_days: list[DaySummary]) -> list[str]:
    period = _nice(report.start) if report.start == report.end else f"{_nice(report.start)} to {_nice(report.end)}"
    lines = [f"{period}: guests paid {fmt(report.total_in)} and the restaurant paid out {fmt(report.total_out)}."]
    if report.net >= 0:
        lines.append(f"Cash position: up {fmt(report.net)} for the period.")
    else:
        lines.append(f"Cash position: down {fmt(-report.net)} for the period. More money went out than came in.")
    if report.tips_cents:
        lines.append(f"Guests also left {fmt(report.tips_cents)} in tips. Tips belong to staff, "
                     "so they are not counted as restaurant money.")
    for d in report.days:
        if d.drawer_variance_cents:
            word = "short" if d.drawer_variance_cents < 0 else "over"
            lines.append(f"The cash drawer was {fmt(abs(d.drawer_variance_cents))} {word} on {_nice(d.business_date)} "
                         f"({_STATUS_PHRASE[d.status]}).")
    if report.label == "Final":
        lines.append("Every day in this report has been reviewed by a manager, so these numbers are final.")
    else:
        waiting = [d for d in sales_days if d.status not in ("Reviewed", "Resolved")]
        lines.append(f"These numbers are not final yet: {len(waiting)} day(s) still need a manager's review."
                     if waiting else "These numbers are not final yet: there is no reviewed activity in this period.")
    return lines


def render_cash_flow(report: CashFlowReport) -> str:
    out = [f"CASH-FLOW REPORT  {report.start} to {report.end}  [{report.label.upper()}]", ""]
    out += [f"  {line}" for line in report.summary]
    out += ["", "Money in (guest payments, not counting tips)"]
    out += [f"  {_METHOD_LABEL[m]:<12}{fmt(c):>14}" for m, c in report.inflows_by_method.items()]
    out += [f"  {'Total in':<12}{fmt(report.total_in):>14}", "", "Money out"]
    out += [f"  {c.capitalize():<12}{fmt(v):>14}" for c, v in report.outflows_by_category.items() if v]
    out += [f"  {'Total out':<12}{fmt(report.total_out):>14}", "",
            f"  {'Net change':<12}{fmt(report.net):>14}", "", "Day by day",
            f"  {'Date':<12}{'In':>12}{'Out':>12}{'Drawer':>12}   Status"]
    for d in report.days:
        drawer = "-" if d.drawer_variance_cents is None else fmt(d.drawer_variance_cents)
        out.append(f"  {d.business_date:<12}{fmt(d.inflow_cents):>12}{fmt(d.outflow_cents):>12}{drawer:>12}   {d.status}")
    return "\n".join(out)


def render_audit(entries: list[AuditEntry]) -> str:
    out = []
    for e in entries:
        change = ""
        if e.before:
            change = f"  {e.before} -> {e.after or {}}"
        elif e.after:
            change = f"  {e.after}"
        out.append(f"{e.at}  {e.actor or '(unknown)':<14} {e.action:<30} {e.entity}#{e.entity_id}{change}")
    return "\n".join(out)
