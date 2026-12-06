"""CP1 Access control: role-based sign-in (NFR-01).

Every service call takes a Session and asks this module whether the role may do it.
Refusals are written to the audit log before the error is raised, so blocked attempts are visible.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import math
import sqlite3
from datetime import datetime, timedelta
from enum import Enum

from .context import Context
from .errors import AuthenticationError, NotFound, PermissionDenied, ValidationError, error
from .models import Role, Session

DEFAULT_PIN_ITERATIONS = 200_000
# A 4-digit PIN has only 10,000 possibilities, so wrong guesses must be limited, not just logged.
MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)


class Permission(str, Enum):
    # The value is the phrase used in "... accounts cannot <value>." messages.
    ADMIN = "manage staff accounts or floor setup"
    MANAGE_FLOOR = "seat guests or manage the waitlist"
    VIEW_GUEST_CONTACT = "view guest contact details"
    UPDATE_TABLE_STATUS = "change table status"
    TAKE_ORDERS = "enter orders"
    RECORD_PAYMENT = "record payments"
    VIEW_ALL_PAYMENTS = "view other staff members' payments"
    REQUEST_CORRECTION = "request a correction"
    APPROVE_CORRECTION = "approve or reject corrections"
    COUNT_DRAWER = "record a cash drawer count"
    RUN_RECONCILIATION = "run or review the daily reconciliation"
    VIEW_ESCALATIONS = "view the escalation queue"
    RESOLVE_ESCALATION = "resolve escalated discrepancies"
    RECORD_OUTFLOW = "record money paid out"
    VIEW_REPORTS = "view cash-flow reports"
    VIEW_AUDIT = "view the audit log"
    REVIEW_ADVICE = "run or review advisory suggestions"


P = Permission
ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.RECEPTIONIST: frozenset({
        P.MANAGE_FLOOR, P.VIEW_GUEST_CONTACT, P.UPDATE_TABLE_STATUS, P.RECORD_PAYMENT,
        P.VIEW_ALL_PAYMENTS, P.REQUEST_CORRECTION, P.COUNT_DRAWER, P.VIEW_ESCALATIONS,
    }),
    Role.SERVER: frozenset({
        P.UPDATE_TABLE_STATUS, P.TAKE_ORDERS, P.RECORD_PAYMENT, P.REQUEST_CORRECTION,
    }),
    Role.MANAGER: frozenset(Permission),
    Role.OWNER: frozenset(Permission),
}

_PIN_RULE = re.compile(r"\d{4,8}")


class AccessControl:
    def __init__(self, ctx: Context, pin_iterations: int = DEFAULT_PIN_ITERATIONS):
        self.ctx = ctx
        self.pin_iterations = pin_iterations

    # -- accounts ---------------------------------------------------------------
    def has_users(self) -> bool:
        return self.ctx.conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def bootstrap_owner(self, username: str, display_name: str, pin: str) -> Session:
        """Create the first account. Only works on an empty database."""
        if self.has_users():
            raise PermissionDenied("Setup is already done. Sign in as an owner or manager to add staff.")
        with self.ctx.conn:
            user_id = self._insert_user(username, display_name, Role.OWNER, pin)
            self.ctx.audit(user_id, "user_created", "user", user_id,
                           after={"username": username, "role": Role.OWNER.value})
        return Session(user_id, username, display_name, Role.OWNER)

    def create_user(self, session: Session, username: str, display_name: str,
                    role: Role | str, pin: str) -> int:
        self.require(session, P.ADMIN)
        role = Role(role)
        with self.ctx.conn:
            user_id = self._insert_user(username, display_name, role, pin)
            self.ctx.audit(session.user_id, "user_created", "user", user_id,
                           after={"username": username, "role": role.value})
        return user_id

    def _insert_user(self, username: str, display_name: str, role: Role, pin: str) -> int:
        username = username.strip().lower()
        issues = []
        if not username or not display_name.strip():
            issues.append(error("missing_name", "A username and display name are required."))
        if not _PIN_RULE.fullmatch(pin or ""):
            issues.append(error("weak_pin", "PINs must be 4 to 8 digits."))
        if issues:
            raise ValidationError(issues)
        salt = os.urandom(16)
        try:
            cur = self.ctx.conn.execute(
                "INSERT INTO users (username, display_name, role, pin_salt, pin_hash, pin_iterations)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (username, display_name.strip(), role.value, salt,
                 _hash(pin, salt, self.pin_iterations), self.pin_iterations),
            )
        except sqlite3.IntegrityError:
            raise ValidationError([error("username_taken", f"The username '{username}' is already in use.")]) from None
        return cur.lastrowid

    def login(self, username: str, pin: str) -> Session:
        username = (username or "").strip().lower()
        row = self.ctx.conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        locked_until = self._locked_until(username, row["id"] if row else None)
        if locked_until is not None:
            with self.ctx.conn:
                self.ctx.audit(None, "login_locked", "user", username)
            minutes = max(1, math.ceil((locked_until - self.ctx.now()).total_seconds() / 60))
            raise AuthenticationError(f"Too many wrong PINs for this account. Try again in {minutes} minute"
                                      f"{'s' if minutes != 1 else ''}.")
        if row is None or not row["active"]:
            _hash(pin or "", b"x" * 16, self.pin_iterations)  # keep timing similar for unknown users
            ok = False
        else:
            ok = hmac.compare_digest(row["pin_hash"], _hash(pin or "", row["pin_salt"], row["pin_iterations"]))
        with self.ctx.conn:
            if not ok:
                self.ctx.audit(None, "login_failed", "user", username)
            else:
                self.ctx.audit(row["id"], "login", "user", row["id"])
        if not ok:
            raise AuthenticationError("Unknown username or wrong PIN.")
        return Session(row["id"], row["username"], row["display_name"], Role(row["role"]))

    def _locked_until(self, username: str, user_id: int | None) -> datetime | None:
        """When the account unlocks, if MAX_FAILED_LOGINS wrong PINs came within LOCKOUT since its last sign-in."""
        since = (self.ctx.now() - LOCKOUT).isoformat(timespec="seconds")
        last_ok = self.ctx.conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM audit_log WHERE action = 'login' AND entity = 'user' AND entity_id = ?",
            (str(user_id),)).fetchone()[0] if user_id is not None else 0
        failures = [r[0] for r in self.ctx.conn.execute(
            "SELECT at FROM audit_log WHERE action = 'login_failed' AND entity = 'user' AND entity_id = ?"
            " AND at >= ? AND id > ? ORDER BY id DESC LIMIT ?", (username, since, last_ok, MAX_FAILED_LOGINS))]
        if len(failures) < MAX_FAILED_LOGINS:
            return None
        return datetime.fromisoformat(failures[-1]) + LOCKOUT

    def find_user(self, username: str) -> sqlite3.Row | None:
        return self.ctx.conn.execute(
            "SELECT * FROM users WHERE username = ? AND active = 1", (username.strip().lower(),)
        ).fetchone()

    def display_name(self, user_id: int | None) -> str | None:
        if user_id is None:
            return None
        row = self.ctx.conn.execute("SELECT display_name FROM users WHERE id = ?", (user_id,)).fetchone()
        return row["display_name"] if row else None

    # -- checks -----------------------------------------------------------------
    def can(self, session: Session, permission: Permission) -> bool:
        return permission in ROLE_PERMISSIONS[session.role]

    def require(self, session: Session, *permissions: Permission) -> None:
        """Pass if the session's role holds any of `permissions`; otherwise log and refuse."""
        self._check_account(session)
        if any(self.can(session, p) for p in permissions):
            return
        self.deny(session, f"{session.role.value} accounts cannot {permissions[0].value}.",
                  "permission", permissions[0].name)

    def deny(self, session: Session, message: str, entity: str, entity_id) -> None:
        """Log a refused attempt (NFR-01) and raise PermissionDenied."""
        with self.ctx.conn:
            self.ctx.audit(session.user_id, "access_denied", entity, entity_id, after={"reason": message})
        raise PermissionDenied(message[0].upper() + message[1:])

    def _check_account(self, session: Session) -> None:
        row = self.ctx.conn.execute("SELECT role, active FROM users WHERE id = ?", (session.user_id,)).fetchone()
        if row is None:
            raise NotFound("This account no longer exists.")
        if not row["active"] or row["role"] != session.role.value:
            raise AuthenticationError("This sign-in is no longer valid. Please sign in again.")


def _hash(pin: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations)
