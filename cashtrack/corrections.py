"""CP4 Named human approval of corrections (REQ-09, REQ-10, NFR-08).

A correction is requested by one person and approved by a different manager or owner. Approval
saves the change as a new version of the transaction; the old version is kept, and the audit
log records the prior value, the new value, who approved it and when.
"""
from __future__ import annotations

import sqlite3

from .access import AccessControl, Permission
from .context import Context
from .errors import InvalidTransition, NotFound, ValidationError, error
from .models import Correction, PaymentMethod, Session
from .orders import balance_due
from .payments import PaymentService, snapshot_version

EDITABLE_FIELDS = ("amount_cents", "tip_cents", "method")


def _parse(field: str, value) -> str:
    if field == "method":
        return PaymentMethod(value).value
    number = int(value)
    if field == "amount_cents" and number <= 0:
        raise ValueError("amount must be more than zero")
    if field == "tip_cents" and number < 0:
        raise ValueError("tip cannot be negative")
    return str(number)


class CorrectionService:
    def __init__(self, ctx: Context, access: AccessControl, payments: PaymentService):
        self.ctx = ctx
        self.access = access
        self.payments = payments

    def request(self, session: Session, transaction_id: int, field: str, new_value, reason: str) -> int:
        self.access.require(session, Permission.REQUEST_CORRECTION)
        txn = self.payments._row(transaction_id)
        self.payments.require_view(session, txn)
        if field not in EDITABLE_FIELDS:
            raise ValidationError([error("invalid_field", f"Only {', '.join(EDITABLE_FIELDS)} can be corrected.")])
        try:
            new_text = _parse(field, new_value)
        except ValueError as exc:
            raise ValidationError([error("invalid_value", f"{new_value!r} is not a valid {field}: {exc}.")]) from None
        old_text = str(txn[field])
        issues = []
        if new_text == old_text:
            issues.append(error("no_change", "The new value is the same as the current one."))
        if not (reason or "").strip():
            issues.append(error("missing_reason", "Explain why the correction is needed."))
        if self.ctx.conn.execute(
                "SELECT 1 FROM corrections WHERE transaction_id = ? AND field = ? AND status = 'pending'",
                (transaction_id, field)).fetchone():
            issues.append(error("already_pending", f"A correction to {field} on this transaction is already waiting."))
        if issues:
            raise ValidationError(issues)
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO corrections (transaction_id, field, old_value, new_value, reason, requested_by,"
                " requested_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (transaction_id, field, old_text, new_text, reason.strip(), session.user_id, self.ctx.stamp()),
            )
            self.ctx.audit(session.user_id, "correction_requested", "correction", cur.lastrowid,
                           after={"transaction_id": transaction_id, "field": field,
                                  "old": old_text, "new": new_text, "reason": reason.strip()})
        return cur.lastrowid

    def approve(self, session: Session, correction_id: int, note: str = "") -> Correction:
        self.access.require(session, Permission.APPROVE_CORRECTION)
        c = self._row(correction_id)
        if c["status"] != "pending":
            raise InvalidTransition(f"Correction #{correction_id} was already {c['status']}.")
        if c["requested_by"] == session.user_id:
            self.access.deny(session, "a correction must be approved by someone other than the person who requested it.",
                             "correction", correction_id)
        txn = self.payments._row(c["transaction_id"])
        field = c["field"]
        if str(txn[field]) != c["old_value"]:
            raise InvalidTransition("The transaction changed after this correction was requested. "
                                    "Reject it and request a new one.")
        new_value = c["new_value"] if field == "method" else int(c["new_value"])
        now = self.ctx.stamp()
        with self.ctx.conn:
            self.ctx.conn.execute(
                "UPDATE corrections SET status = 'approved', decided_by = ?, decided_at = ?, note = ? WHERE id = ?",
                (session.user_id, now, note.strip() or None, correction_id))
            # `field` is one of EDITABLE_FIELDS (checked on request), so it is safe to place in SQL.
            self.ctx.conn.execute(
                f"UPDATE transactions SET {field} = ?, version = version + 1, last_correction_id = ? WHERE id = ?",
                (new_value, correction_id, txn["id"]))
            snapshot_version(self.ctx.conn, txn["id"], now, session.user_id)
            owed = balance_due(self.ctx.conn, txn["order_id"])
            self.ctx.conn.execute(
                "UPDATE orders SET status = CASE WHEN ? <= 0 THEN 'paid' ELSE 'billed' END"
                " WHERE id = ? AND status != 'open'", (owed, txn["order_id"]))
            self.ctx.audit(session.user_id, "correction_approved", "transaction", txn["id"],
                           before={field: txn[field], "version": txn["version"]},
                           after={field: new_value, "version": txn["version"] + 1, "correction_id": correction_id,
                                  "requested_by": self.access.display_name(c["requested_by"])})
        return self.get(session, correction_id)

    def reject(self, session: Session, correction_id: int, note: str) -> Correction:
        self.access.require(session, Permission.APPROVE_CORRECTION)
        c = self._row(correction_id)
        if c["status"] != "pending":
            raise InvalidTransition(f"Correction #{correction_id} was already {c['status']}.")
        if not (note or "").strip():
            raise ValidationError([error("missing_note", "Say why the correction is rejected.")])
        with self.ctx.conn:
            self.ctx.conn.execute(
                "UPDATE corrections SET status = 'rejected', decided_by = ?, decided_at = ?, note = ? WHERE id = ?",
                (session.user_id, self.ctx.stamp(), note.strip(), correction_id))
            self.ctx.audit(session.user_id, "correction_rejected", "correction", correction_id,
                           before={"status": "pending"}, after={"status": "rejected", "note": note.strip()})
        return self.get(session, correction_id)

    def pending(self, session: Session) -> list[Correction]:
        self.access.require(session, Permission.APPROVE_CORRECTION)
        ids = [r["id"] for r in self.ctx.conn.execute("SELECT id FROM corrections WHERE status = 'pending' ORDER BY id")]
        return [self.get(session, i) for i in ids]

    def get(self, session: Session, correction_id: int) -> Correction:
        self.access.require(session, Permission.REQUEST_CORRECTION, Permission.APPROVE_CORRECTION)
        r = self._row(correction_id)
        name = self.access.display_name
        return Correction(r["id"], r["transaction_id"], r["field"], r["old_value"], r["new_value"], r["reason"],
                          name(r["requested_by"]), r["requested_at"], r["status"], name(r["decided_by"]),
                          r["decided_at"], r["note"])

    def _row(self, correction_id: int) -> sqlite3.Row:
        row = self.ctx.conn.execute("SELECT * FROM corrections WHERE id = ?", (correction_id,)).fetchone()
        if row is None:
            raise NotFound(f"There is no correction #{correction_id}.")
        return row
