"""Shared test setup: a small restaurant with one person in each role and a controllable clock."""
from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

from cashtrack import CashTracker, Role

DAY = "2026-12-04"

# Tests never call the real language model; test_explainer.py uses a fake one.
os.environ.pop("CASHTRACK_AI", None)


class FakeClock:
    def __init__(self, start: datetime = datetime(2026, 12, 4, 11, 0)):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> None:
        self.current += timedelta(**kwargs)


class RestaurantTestCase(unittest.TestCase):
    tables = 6

    def setUp(self) -> None:
        self.clock = FakeClock()
        self.app = CashTracker(":memory:", clock=self.clock, pin_iterations=1_000)
        owner = self.app.access.bootstrap_owner("owner", "Pat Owner", "9999")
        for username, name, role, pin in [("gm", "Morgan GM", Role.MANAGER, "1111"),
                                          ("host", "Riley Host", Role.RECEPTIONIST, "2222"),
                                          ("sam", "Sam Server", Role.SERVER, "3333"),
                                          ("dana", "Dana Server", Role.SERVER, "4444")]:
            self.app.access.create_user(owner, username, name, role, pin)
        login = self.app.access.login
        self.staff = SimpleNamespace(owner=owner, gm=login("gm", "1111"), host=login("host", "2222"),
                                     sam=login("sam", "3333"), dana=login("dana", "4444"))
        for n in range(1, self.tables + 1):
            self.app.floor.add_table(owner, f"T{n}", 4)

    def tearDown(self) -> None:
        self.app.close()

    def serve(self, table: str, server=None, items=(("Burger", 1, 1450), ("Soda", 1, 300)),
              party: str = "Guest", channel: str = "in_person") -> int:
        """Seat a party, take its order and present the bill. Returns the order id."""
        server = server or self.staff.sam
        self.app.floor.seat_party(self.staff.host, table, server.username, party_name=party, party_size=2,
                                  channel=channel)
        order_id = self.app.orders.open_order(server, table)
        for desc, qty, cents in items:
            self.app.orders.add_item(server, order_id, desc, qty, cents)
        self.app.orders.present_bill(server, order_id)
        return order_id

    def serve_and_pay(self, table: str, method: str = "card", server=None, **kw) -> int:
        """Serve a table, pay in full, release and reset it. Returns the transaction id."""
        server = server or self.staff.sam
        order_id = self.serve(table, server, **kw)
        total = self.app.orders.bill(server, order_id).total_cents
        result = self.app.payments.record_payment(server, order_id, total, method)
        self.app.floor.set_status(server, table, "needs_reset")
        self.app.floor.set_status(self.staff.host, table, "open")
        return result.transaction.id

    def raw(self, sql: str, *args):
        return self.app.ctx.conn.execute(sql, args).fetchall()
