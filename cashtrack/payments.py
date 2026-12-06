"""Payment capture with CP2 input validation, plus the digital receipt store (REQ-01, REQ-02, REQ-03)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .access import AccessControl, Permission
from .context import Context
from .errors import NotFound, ValidationError, error, warning
from .models import Channel, Issue, PaymentMethod, PaymentResult, Receipt, Session, Transaction
from .money import fmt
from .orders import OrderService, balance_due

DUPLICATE_WINDOW = timedelta(minutes=10)

_TXN_SQL = (
    "SELECT t.*, s.table_id, o.server_id, u.display_name AS entered_by_name FROM transactions t"
    " JOIN orders o ON o.id = t.order_id JOIN seatings s ON s.id = o.seating_id"
    " JOIN users u ON u.id = t.entered_by"
)


def snapshot_version(conn: sqlite3.Connection, transaction_id: int, at: str, actor_id: int) -> None:
    """Copy the transaction's current values into its append-only history."""
    conn.execute(
        "INSERT INTO transaction_versions (transaction_id, version, amount_cents, tip_cents, method,"
        " recorded_at, recorded_by, correction_id)"
        " SELECT id, version, amount_cents, tip_cents, method, ?, ?, last_correction_id"
        " FROM transactions WHERE id = ?",
        (at, actor_id, transaction_id),
    )


class PaymentService:
    def __init__(self, ctx: Context, access: AccessControl, orders: OrderService):
        self.ctx = ctx
        self.access = access
        self.orders = orders

    # -- CP2 validation -------------------------------------------------------------
    def validate(self, session: Session, order_id: int, amount_cents: int | None,
                 method: PaymentMethod | str | None, tip_cents: int = 0) -> list[Issue]:
        """Check a payment before it is saved. Returns every issue found; saves nothing."""
        self.access.require(session, Permission.RECORD_PAYMENT)
        order = self.orders.load(order_id)
        self.orders.check_access(session, order, "record a payment")
        method = method.value if isinstance(method, PaymentMethod) else method
        return self._check(order, amount_cents, method, tip_cents)

    def _check(self, order, amount_cents, method, tip_cents) -> list[Issue]:
        issues: list[Issue] = []
        if not method:
            issues.append(error("missing_method", "Choose how the guest paid: cash, card, check or e-pay."))
        elif method not in {m.value for m in PaymentMethod}:
            issues.append(error("invalid_method", f"'{method}' is not an accepted payment method."))
        if not isinstance(amount_cents, int) or amount_cents <= 0:
            issues.append(error("invalid_amount", "Enter the amount paid; it must be more than $0.00."))
        if not isinstance(tip_cents, int) or tip_cents < 0:
            issues.append(error("invalid_tip", "The tip cannot be negative."))
        if order["status"] == "open":
            issues.append(error("bill_not_presented",
                                "Present the bill first so the payment can be matched to the check total."))
        elif order["status"] == "paid":
            issues.append(error("already_paid", f"The check for table {order['table_id']} is already fully paid."))
        if issues:
            return issues

        owed = balance_due(self.ctx.conn, order["id"])
        if amount_cents > owed:
            issues.append(warning(
                "overpayment",
                f"{fmt(amount_cents)} is {fmt(amount_cents - owed)} more than the {fmt(owed)} still owed. "
                "For cash, enter the check amount, not the cash handed over."))
        elif amount_cents < owed:
            issues.append(warning(
                "partial_payment",
                f"{fmt(amount_cents)} leaves {fmt(owed - amount_cents)} unpaid on this check (fine for split checks)."))
        since = (self.ctx.now() - DUPLICATE_WINDOW).isoformat(timespec="seconds")
        if self.ctx.conn.execute(
                "SELECT 1 FROM transactions WHERE order_id = ? AND amount_cents = ? AND method = ? AND created_at >= ?",
                (order["id"], amount_cents, method, since)).fetchone():
            issues.append(warning("possible_duplicate",
                                  f"A {method} payment of {fmt(amount_cents)} was entered for this check "
                                  f"in the last {DUPLICATE_WINDOW.seconds // 60} minutes."))
        return issues

    # -- capture -------------------------------------------------------------------
    def record_payment(self, session: Session, order_id: int, amount_cents: int,
                       method: PaymentMethod | str, tip_cents: int = 0,
                       acknowledge_warnings: bool = False) -> PaymentResult:
        """Save a payment and issue its receipt.

        Raises ValidationError if there are errors, or warnings the user has not acknowledged.
        """
        method = method.value if isinstance(method, PaymentMethod) else method
        issues = self.validate(session, order_id, amount_cents, method, tip_cents)
        warnings = [i for i in issues if not i.is_error]
        if any(i.is_error for i in issues) or (warnings and not acknowledge_warnings):
            raise ValidationError(issues)

        order = self.orders.load(order_id)
        now = self.ctx.stamp()
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO transactions (order_id, amount_cents, tip_cents, method, channel, entered_by,"
                " created_at, business_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (order_id, amount_cents, tip_cents, method, order["channel"], session.user_id, now,
                 order["business_date"]),  # the order's day, so a check paid after midnight stays on its day
            )
            txn_id = cur.lastrowid
            snapshot_version(self.ctx.conn, txn_id, now, session.user_id)
            remaining = balance_due(self.ctx.conn, order_id)
            body = _receipt_text(txn_id, order, now, amount_cents, tip_cents, method, remaining, session.display_name)
            rcpt = self.ctx.conn.execute(
                "INSERT INTO receipts (transaction_id, table_id, issued_at, business_date, amount_cents, body)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (txn_id, order["table_id"], now, order["business_date"], amount_cents, body),
            )
            if remaining <= 0:
                self.ctx.conn.execute("UPDATE orders SET status = 'paid' WHERE id = ?", (order_id,))
            self.ctx.audit(session.user_id, "payment_recorded", "transaction", txn_id,
                           after={"order_id": order_id, "amount_cents": amount_cents, "tip_cents": tip_cents,
                                  "method": method, "acknowledged_warnings": [w.code for w in warnings]})
        return PaymentResult(self._to_txn(self._row(txn_id)), self._receipt(rcpt.lastrowid), warnings, remaining)

    # -- lookups -------------------------------------------------------------------
    def get(self, session: Session, transaction_id: int) -> Transaction:
        row = self._row(transaction_id)
        self.require_view(session, row)
        return self._to_txn(row)

    def list(self, session: Session, business_date: str | None = None) -> list[Transaction]:
        """Transactions for a day. Servers only see their own (NFR-01)."""
        self.access.require(session, Permission.RECORD_PAYMENT, Permission.VIEW_ALL_PAYMENTS)
        rows = self.ctx.conn.execute(_TXN_SQL + " WHERE t.business_date = ? ORDER BY t.id",
                                     (business_date or self.ctx.today(),))
        return [self._to_txn(r) for r in rows if self.can_view(session, r)]

    def versions(self, session: Session, transaction_id: int) -> list[dict]:
        self.require_view(session, self._row(transaction_id))
        rows = self.ctx.conn.execute(
            "SELECT v.*, u.display_name AS recorded_by_name FROM transaction_versions v"
            " JOIN users u ON u.id = v.recorded_by WHERE transaction_id = ? ORDER BY version",
            (transaction_id,))
        return [dict(r) for r in rows]

    def find_receipts(self, session: Session, business_date: str | None = None, table_id: str | None = None,
                      amount_cents: int | None = None) -> list[Receipt]:
        """REQ-02: search the digital receipt store by date, table or amount."""
        self.access.require(session, Permission.VIEW_ALL_PAYMENTS)
        sql, args = "SELECT * FROM receipts WHERE 1=1", []
        if business_date:
            sql += " AND business_date = ?"
            args.append(business_date)
        if table_id:
            sql += " AND table_id = ?"
            args.append(table_id.strip().upper())
        if amount_cents is not None:
            sql += " AND amount_cents = ?"
            args.append(amount_cents)
        return [self._to_receipt(r) for r in self.ctx.conn.execute(sql + " ORDER BY id", args)]

    def can_view(self, session: Session, row: sqlite3.Row) -> bool:
        return (self.access.can(session, Permission.VIEW_ALL_PAYMENTS)
                or row["entered_by"] == session.user_id or row["server_id"] == session.user_id)

    def require_view(self, session: Session, row: sqlite3.Row) -> None:
        self.access.require(session, Permission.RECORD_PAYMENT, Permission.VIEW_ALL_PAYMENTS)
        if not self.can_view(session, row):
            self.access.deny(session, f"you can only view payments for your own tables (transaction #{row['id']}).",
                             "transaction", row["id"])

    def _row(self, transaction_id: int) -> sqlite3.Row:
        row = self.ctx.conn.execute(_TXN_SQL + " WHERE t.id = ?", (transaction_id,)).fetchone()
        if row is None:
            raise NotFound(f"There is no transaction #{transaction_id}.")
        return row

    def _receipt(self, receipt_id: int) -> Receipt:
        return self._to_receipt(self.ctx.conn.execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,)).fetchone())

    @staticmethod
    def _to_txn(r: sqlite3.Row) -> Transaction:
        return Transaction(r["id"], r["order_id"], r["table_id"], r["amount_cents"], r["tip_cents"],
                           PaymentMethod(r["method"]), Channel(r["channel"]), r["entered_by_name"],
                           r["created_at"], r["business_date"], r["version"])

    @staticmethod
    def _to_receipt(r: sqlite3.Row) -> Receipt:
        return Receipt(r["id"], r["transaction_id"], r["table_id"], r["issued_at"], r["business_date"],
                       r["amount_cents"], r["body"])


def _receipt_text(txn_id, order, at, amount, tip, method, remaining, entered_by) -> str:
    issued = datetime.fromisoformat(at).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"Receipt for transaction #{txn_id}",
        f"Table {order['table_id']}  |  {issued}",
        f"{'Check total:':<18}{fmt(order['total_cents'])}",
        f"{f'Paid ({method}):':<18}{fmt(amount)}",
    ]
    if tip:
        lines.append(f"{'Tip:':<18}{fmt(tip)}")
    lines += [f"{'Still owed:':<18}{fmt(max(remaining, 0))}",
              f"Server: {order['server_name']}  |  Entered by: {entered_by}"]
    return "\n".join(lines)
