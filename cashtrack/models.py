"""Shared vocabulary: roles, payment methods, statuses and the records services return."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Role(str, Enum):
    RECEPTIONIST = "receptionist"
    SERVER = "server"
    MANAGER = "manager"
    OWNER = "owner"


class PaymentMethod(str, Enum):
    """REQ-01: the four payment types accepted at bill presentation."""
    CASH = "cash"
    CARD = "card"
    CHECK = "check"
    EPAY = "epay"


class Channel(str, Enum):
    """NFR-03: where the party's request came from (the report's information sources)."""
    IN_PERSON = "in_person"
    EMAIL = "email"
    PHONE = "phone"
    TEXT = "text"
    POSTAL_MAIL = "postal_mail"


class TableStatus(str, Enum):
    """REQ-06: the three table states the receptionist needs to see."""
    OPEN = "open"
    SEATED = "seated"
    NEEDS_RESET = "needs_reset"


class ReviewStatus(str, Enum):
    """NFR-04: reconciliation review states."""
    PENDING = "Pending"
    REVIEWED = "Reviewed"
    ESCALATED = "Escalated"
    RESOLVED = "Resolved"


FINAL_STATUSES = frozenset({ReviewStatus.REVIEWED, ReviewStatus.RESOLVED})


class OutflowCategory(str, Enum):
    PAYROLL = "payroll"
    VENDOR = "vendor"
    RENT = "rent"
    UTILITIES = "utilities"
    OTHER = "other"


@dataclass(frozen=True)
class Session:
    user_id: int
    username: str
    display_name: str
    role: Role


@dataclass(frozen=True)
class Issue:
    """A problem found by input validation (CP2). Errors block; warnings need acknowledgement."""
    code: str
    message: str
    severity: str  # "error" or "warning"

    @property
    def is_error(self) -> bool:
        return self.severity == "error"


@dataclass(frozen=True)
class TableView:
    table_id: str
    seats: int
    status: TableStatus
    party_name: str | None
    server_name: str | None
    updated_at: str


@dataclass(frozen=True)
class WaitlistEntry:
    id: int
    party_name: str
    party_size: int
    channel: Channel
    contact: str | None  # hidden (None) for roles without guest-contact access
    added_at: str
    status: str


@dataclass(frozen=True)
class Handoff:
    """REQ-07: one receptionist-to-server table assignment."""
    seating_id: int
    table_id: str
    party_name: str
    party_size: int
    channel: Channel
    receptionist: str
    server: str
    seated_at: str


@dataclass(frozen=True)
class BillLine:
    description: str
    quantity: int
    unit_cents: int

    @property
    def line_cents(self) -> int:
        return self.quantity * self.unit_cents


@dataclass(frozen=True)
class Bill:
    order_id: int
    table_id: str
    server: str
    status: str
    lines: list[BillLine]
    total_cents: int
    paid_cents: int

    @property
    def balance_cents(self) -> int:
        return self.total_cents - self.paid_cents


@dataclass(frozen=True)
class Transaction:
    id: int
    order_id: int
    table_id: str
    amount_cents: int
    tip_cents: int
    method: PaymentMethod
    channel: Channel
    entered_by: str
    created_at: str
    business_date: str
    version: int


@dataclass(frozen=True)
class Receipt:
    id: int
    transaction_id: int
    table_id: str
    issued_at: str
    business_date: str
    amount_cents: int
    body: str


@dataclass(frozen=True)
class PaymentResult:
    transaction: Transaction
    receipt: Receipt
    acknowledged_warnings: list[Issue]
    balance_remaining_cents: int


@dataclass(frozen=True)
class Correction:
    id: int
    transaction_id: int
    field: str
    old_value: str
    new_value: str
    reason: str
    requested_by: str
    requested_at: str
    status: str
    decided_by: str | None
    decided_at: str | None
    note: str | None


@dataclass(frozen=True)
class Reconciliation:
    business_date: str
    expected_sales_cents: int
    recorded_payments_cents: int
    sales_variance_cents: int
    cash_recorded_cents: int
    opening_float_cents: int | None
    counted_cash_cents: int | None
    drawer_variance_cents: int | None
    findings: list[str]
    status: ReviewStatus
    updated_at: str
    reviewed_by: str | None
    note: str | None

    @property
    def is_final(self) -> bool:
        return self.status in FINAL_STATUSES


@dataclass(frozen=True)
class Advice:
    """NFR-07: an advisory suggestion. It never changes records by itself."""
    id: int
    business_date: str
    kind: str
    message: str
    confidence: float
    status: str
    proposal: dict | None
    decided_by: str | None
    note: str | None
    correction_id: int | None
    explanation: str | None = None
    explained_by: str | None = None

    @property
    def confidence_label(self) -> str:
        level = "high" if self.confidence >= 0.8 else "medium" if self.confidence >= 0.5 else "low"
        return f"{level} ({self.confidence:.0%})"


@dataclass(frozen=True)
class AuditEntry:
    id: int
    at: str
    actor: str | None
    action: str
    entity: str
    entity_id: str
    before: dict | None
    after: dict | None


@dataclass(frozen=True)
class DaySummary:
    business_date: str
    inflow_cents: int
    outflow_cents: int
    drawer_variance_cents: int | None
    status: str  # a ReviewStatus value or "Not reconciled"


@dataclass
class CashFlowReport:
    start: str
    end: str
    inflows_by_method: dict[str, int]
    tips_cents: int
    outflows_by_category: dict[str, int]
    days: list[DaySummary]
    label: str  # "Final" or "Candidate"
    summary: list[str] = field(default_factory=list)

    @property
    def total_in(self) -> int:
        return sum(self.inflows_by_method.values())

    @property
    def total_out(self) -> int:
        return sum(self.outflows_by_category.values())

    @property
    def net(self) -> int:
        return self.total_in - self.total_out
