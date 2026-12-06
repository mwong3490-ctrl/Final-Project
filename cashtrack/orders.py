"""Order entry / POS: builds the check that a payment will later be matched against."""
from __future__ import annotations

import sqlite3

from .access import AccessControl, Permission
from .context import Context
from .errors import InvalidTransition, NotFound, ValidationError, error
from .models import Bill, BillLine, Role, Session


def order_total(conn: sqlite3.Connection, order_id: int) -> int:
    """The frozen bill total once presented; the running total of items before that."""
    row = conn.execute("SELECT total_cents FROM orders WHERE id = ?", (order_id,)).fetchone()
    if row is not None and row["total_cents"] is not None:
        return row["total_cents"]
    return conn.execute(
        "SELECT COALESCE(SUM(quantity * unit_cents), 0) FROM order_items WHERE order_id = ?", (order_id,)
    ).fetchone()[0]


def amount_paid(conn: sqlite3.Connection, order_id: int) -> int:
    return conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions WHERE order_id = ?", (order_id,)
    ).fetchone()[0]


def balance_due(conn: sqlite3.Connection, order_id: int) -> int:
    return order_total(conn, order_id) - amount_paid(conn, order_id)


class OrderService:
    def __init__(self, ctx: Context, access: AccessControl):
        self.ctx = ctx
        self.access = access

    def open_order(self, session: Session, table_id: str) -> int:
        self.access.require(session, Permission.TAKE_ORDERS)
        table_id = table_id.strip().upper()
        seating = self.ctx.conn.execute(
            "SELECT s.* FROM dining_tables t JOIN seatings s ON s.id = t.current_seating_id"
            " WHERE t.id = ? AND t.status = 'seated'", (table_id,)
        ).fetchone()
        if seating is None:
            raise ValidationError([error("table_not_seated", f"Table {table_id} has no seated party.")])
        if session.role is Role.SERVER and seating["server_id"] != session.user_id:
            self.access.deny(session, f"table {table_id} is assigned to another server.", "table", table_id)
        existing = self.ctx.conn.execute(
            "SELECT id FROM orders WHERE seating_id = ? AND status = 'open'", (seating["id"],)
        ).fetchone()
        if existing:
            raise ValidationError([error("order_exists", f"Table {table_id} already has open order #{existing['id']}.")])
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO orders (seating_id, server_id, opened_at, business_date) VALUES (?, ?, ?, ?)",
                (seating["id"], seating["server_id"], self.ctx.stamp(), seating["business_date"]),
            )
            self.ctx.audit(session.user_id, "order_opened", "order", cur.lastrowid, after={"table": table_id})
        return cur.lastrowid

    def add_item(self, session: Session, order_id: int, description: str, quantity: int, unit_cents: int) -> int:
        self.access.require(session, Permission.TAKE_ORDERS)
        order = self.load(order_id)
        self.check_access(session, order, "add items")
        if order["status"] != "open":
            raise InvalidTransition(f"Order #{order_id} has already been billed; items can no longer be added.")
        issues = []
        if not (description or "").strip():
            issues.append(error("missing_description", "Each item needs a description."))
        if not isinstance(quantity, int) or quantity < 1:
            issues.append(error("invalid_quantity", "Quantity must be a whole number of at least 1."))
        if not isinstance(unit_cents, int) or unit_cents < 0:
            issues.append(error("invalid_price", "Price cannot be negative."))
        if issues:
            raise ValidationError(issues)
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO order_items (order_id, description, quantity, unit_cents, added_by, added_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (order_id, description.strip(), quantity, unit_cents, session.user_id, self.ctx.stamp()),
            )
            self.ctx.audit(session.user_id, "item_added", "order", order_id,
                           after={"description": description.strip(), "quantity": quantity, "unit_cents": unit_cents})
        return cur.lastrowid

    def present_bill(self, session: Session, order_id: int) -> Bill:
        """Workflow step 6: freeze the check total so payments can be matched to it."""
        self.access.require(session, Permission.TAKE_ORDERS)
        order = self.load(order_id)
        self.check_access(session, order, "present the bill")
        if order["status"] != "open":
            raise InvalidTransition(f"The bill for order #{order_id} was already presented.")
        total = order_total(self.ctx.conn, order_id)
        has_items = self.ctx.conn.execute("SELECT 1 FROM order_items WHERE order_id = ?", (order_id,)).fetchone()
        if not has_items:
            raise ValidationError([error("empty_order", "Add at least one item before presenting the bill.")])
        with self.ctx.conn:
            self.ctx.conn.execute(
                "UPDATE orders SET status = 'billed', billed_at = ?, total_cents = ? WHERE id = ?",
                (self.ctx.stamp(), total, order_id),
            )
            self.ctx.audit(session.user_id, "bill_presented", "order", order_id, after={"total_cents": total})
        return self.bill(session, order_id)

    def bill(self, session: Session, order_id: int) -> Bill:
        self.access.require(session, Permission.TAKE_ORDERS, Permission.RECORD_PAYMENT)
        order = self.load(order_id)
        self.check_access(session, order, "view the bill")
        lines = [BillLine(r["description"], r["quantity"], r["unit_cents"]) for r in self.ctx.conn.execute(
            "SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_id,))]
        return Bill(order_id, order["table_id"], order["server_name"], order["status"], lines,
                    order_total(self.ctx.conn, order_id), amount_paid(self.ctx.conn, order_id))

    def current_order(self, session: Session, table_id: str) -> Bill | None:
        """The latest order for the party now seated at a table, or None if there is none yet."""
        self.access.require(session, Permission.TAKE_ORDERS, Permission.RECORD_PAYMENT)
        row = self.ctx.conn.execute(
            "SELECT o.id FROM dining_tables t JOIN orders o ON o.seating_id = t.current_seating_id"
            " WHERE t.id = ? ORDER BY o.id DESC LIMIT 1", (table_id.strip().upper(),)
        ).fetchone()
        return None if row is None else self.bill(session, row["id"])

    # -- helpers shared with payments -------------------------------------------------
    def load(self, order_id: int) -> sqlite3.Row:
        row = self.ctx.conn.execute(
            "SELECT o.*, s.table_id, s.channel, u.display_name AS server_name FROM orders o"
            " JOIN seatings s ON s.id = o.seating_id JOIN users u ON u.id = o.server_id WHERE o.id = ?",
            (order_id,),
        ).fetchone()
        if row is None:
            raise NotFound(f"There is no order #{order_id}.")
        return row

    def check_access(self, session: Session, order: sqlite3.Row, action: str) -> None:
        """Servers may only work on their own tables (NFR-01)."""
        if session.role is Role.SERVER and order["server_id"] != session.user_id:
            self.access.deny(session, f"servers cannot {action} for another server's table ({order['table_id']}).",
                             "order", order["id"])
