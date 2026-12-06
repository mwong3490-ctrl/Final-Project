"""CashTracker wires the services together. It is the one object callers need."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from .access import DEFAULT_PIN_ITERATIONS, AccessControl
from .advisory import AdvisoryService
from .context import Context
from .corrections import CorrectionService
from .db import connect
from .explainer import Explainer, default_explainer
from .floor import FloorService
from .orders import OrderService
from .payments import PaymentService
from .reconciliation import DEFAULT_TOLERANCE_CENTS, ReconciliationService
from .reports import ReportService


class CashTracker:
    def __init__(self, db_path: str = ":memory:", clock: Callable[[], datetime] | None = None,
                 tolerance_cents: int = DEFAULT_TOLERANCE_CENTS, pin_iterations: int = DEFAULT_PIN_ITERATIONS,
                 explainer: Explainer | None = None):
        self.ctx = Context(connect(db_path), clock or datetime.now)
        self.access = AccessControl(self.ctx, pin_iterations)
        self.floor = FloorService(self.ctx, self.access)
        self.orders = OrderService(self.ctx, self.access)
        self.payments = PaymentService(self.ctx, self.access, self.orders)
        self.corrections = CorrectionService(self.ctx, self.access, self.payments)
        self.reconciliation = ReconciliationService(self.ctx, self.access, tolerance_cents)
        self.reports = ReportService(self.ctx, self.access)
        self.advisor = AdvisoryService(self.ctx, self.access, self.corrections, tolerance_cents,
                                      explainer if explainer is not None else default_explainer())

    def close(self) -> None:
        self.ctx.conn.close()

    def __enter__(self) -> "CashTracker":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
