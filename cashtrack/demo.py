"""A scripted walk through the workflow in the report, from seating to the owner's weekly report.

Four ordinary days are simulated first so the reconciliation history and forecast have data.
Day five is narrated step by step and follows the scenario diagram in the report.
"""
from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta
from typing import Callable

from .errors import CashTrackError, ValidationError
from .models import Channel, Role
from .money import fmt
from .reports import render_audit, render_cash_flow
from .tracker import CashTracker

MENU = [("Burger", 1450), ("Salad", 1100), ("Pasta", 1675), ("Fish tacos", 1525),
        ("Soda", 300), ("Iced tea", 325), ("Dessert", 850)]
START = date(2026, 11, 30)  # a Monday
FLOAT = 20000  # $200.00 of starting cash in the drawer


class ScriptedClock:
    def __init__(self, start: datetime):
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def tick(self, minutes: int = 3) -> None:
        self.current += timedelta(minutes=minutes)

    def set_day(self, day: date, hour: int = 11) -> None:
        self.current = datetime.combine(day, time(hour))


def run_demo(db_path: str = ":memory:", out: Callable[[str], None] = print) -> CashTracker:
    clock = ScriptedClock(datetime.combine(START, time(10)))
    app = CashTracker(db_path, clock=clock, pin_iterations=20_000)
    owner = app.access.bootstrap_owner("owner", "Pat (owner)", "4321")
    for username, name, role, pin in [("gm", "Morgan (GM)", Role.MANAGER, "1111"),
                                      ("host", "Riley (host)", Role.RECEPTIONIST, "2222"),
                                      ("sam", "Sam (server)", Role.SERVER, "3333"),
                                      ("dana", "Dana (server)", Role.SERVER, "4444")]:
        app.access.create_user(owner, username, name, role, pin)
    for n in range(1, 7):
        app.floor.add_table(owner, f"T{n}", 4)
    gm, host = app.access.login("gm", "1111"), app.access.login("host", "2222")
    sam, dana = app.access.login("sam", "3333"), app.access.login("dana", "4444")

    rng = random.Random(4010)
    for offset, drawer_gap in enumerate([0, 0, -1500, 0]):  # day 3 is $15 short
        _quiet_day(app, clock, START + timedelta(days=offset), drawer_gap, rng, gm, host, sam, dana)

    day = START + timedelta(days=4)
    clock.set_day(day, 17)
    banner = lambda title: out(f"\n=== {title} " + "=" * max(0, 66 - len(title)))  # noqa: E731
    out(f"Restaurant cash tracking demo. Days {START} to {day - timedelta(days=1)} were simulated; "
        f"{day} is narrated below.")

    banner("1. Waitlist, seating and handoff (REQ-06, REQ-07)")
    w1 = app.floor.add_to_waitlist(host, "Garcia", 4, Channel.PHONE, contact="555-0142")
    app.floor.add_to_waitlist(host, "Lee", 2, Channel.IN_PERSON)
    app.floor.seat_party(host, "T1", "sam", waitlist_id=w1)
    app.floor.seat_party(host, "T2", "dana", party_name="Lee", party_size=2)
    for t in ("T3", "T4"):
        clock.tick()
        app.floor.seat_party(host, t, "sam" if t == "T3" else "dana", party_name=f"Walk-in {t}", party_size=2)
    for view in app.floor.board(host):
        out(f"  {view.table_id}: {view.status.value:<12} {view.party_name or '':<12} {view.server_name or ''}")
    out(f"  Servers see the waitlist without contact details: {[e.contact for e in app.floor.waitlist(sam)]}")

    banner("2. Orders and bills")
    orders = {}
    for table, server, items in [("T1", sam, [("Burger", 2, 1450), ("Pasta", 2, 1675), ("Soda", 4, 300)]),
                                 ("T2", dana, [("Salad", 2, 1100), ("Iced tea", 2, 325)]),
                                 ("T3", sam, [("Fish tacos", 2, 1525), ("Soda", 1, 300)]),
                                 ("T4", dana, [("Pasta", 1, 1675), ("Dessert", 1, 850)])]:
        oid = app.orders.open_order(server, table)
        for desc, qty, price in items:
            app.orders.add_item(server, oid, desc, qty, price)
        clock.tick(40)
        bill = app.orders.present_bill(server, oid)
        orders[table] = oid
        out(f"  {table} check: {fmt(bill.total_cents)}")

    banner("3. Payment capture with CP2 validation (REQ-01, REQ-03)")
    app.payments.record_payment(sam, orders["T1"], 7450, "card", tip_cents=1400)
    out("  T1 paid by card, $74.50 + $14.00 tip: saved, receipt issued.")
    _attempt(out, "T2 entered with no payment method",
             lambda: app.payments.record_payment(dana, orders["T2"], 2850, None))
    _attempt(out, "T2 entered as $285.00 on a $28.50 check",
             lambda: app.payments.record_payment(dana, orders["T2"], 28500, "epay"))
    app.payments.record_payment(dana, orders["T2"], 2850, "epay")
    out("  T2 re-entered correctly as $28.50 e-pay: saved.")
    app.payments.record_payment(sam, orders["T3"], 3350, "cash")
    out("  T3 paid $33.50 cash: saved.")
    clock.tick(5)
    result = app.payments.record_payment(dana, orders["T4"], 25250, "cash", acknowledge_warnings=True)
    out(f"  T4 rushed: Dana typed $252.50 for a $25.25 cash check and clicked past the warning "
        f"({result.acknowledged_warnings[0].code}). Saved as transaction #{result.transaction.id}.")
    out("  Receipt stored digitally (REQ-02):")
    out("    " + result.receipt.body.replace("\n", "\n    "))

    banner("4. Access control (CP1, NFR-01)")
    _attempt(out, "Sam (server) opens Dana's T4 payment",
             lambda: app.payments.get(sam, result.transaction.id))
    _attempt(out, "Sam (server) runs the end-of-day reconciliation",
             lambda: app.reconciliation.run(sam, day.isoformat()))

    banner("5. Close: drawer count and reconciliation (REQ-04, CP3)")
    clock.tick(150)
    for t in ("T1", "T2", "T3", "T4"):
        app.floor.set_status(sam if t in ("T1", "T3") else dana, t, "needs_reset")
    # $200 float + $33.50 real cash for T3 + $25.25 real cash for T4, minus $20 of change given wrong.
    counted = FLOAT + 3350 + 2525 - 2000
    app.reconciliation.record_drawer_count(host, FLOAT, counted, day.isoformat())
    recon = app.reconciliation.run(gm, day.isoformat())
    out(f"  Status: {recon.status.value}")
    for finding in recon.findings:
        out(f"  - {finding}")
    # Money out is entered at the close so the advisor's forecast (section 7) sees the week's bills.
    app.reports.record_outflow(owner, "payroll", 86000, "Part-time wages for the week", day.isoformat())
    app.reports.record_outflow(gm, "vendor", 41250, "Produce delivery", (day - timedelta(days=2)).isoformat())
    out("  Money out entered: $860.00 payroll (today) and $412.50 produce delivery (Wed Dec 2).")

    banner("6. Escalation queue (REQ-05): the receptionist sees it too")
    for r in app.reconciliation.queue(host):
        out(f"  {r.business_date}: {r.status.value}, payments vs checks {fmt(r.sales_variance_cents)}, "
            f"drawer {fmt(r.drawer_variance_cents)}")

    clock.tick(10)
    banner("7. AI advisory suggestions with CP5 accept/reject (NFR-07)")
    advice = app.advisor.analyze(gm, day.isoformat())
    for a in advice:
        out(f"  #{a.id} [{a.kind}, confidence {a.confidence_label}] {a.message}")
        if a.explanation:
            out(f"      In plain words ({a.explained_by}): {a.explanation}")
    slip = next(a for a in advice if a.kind == "decimal_slip")
    accepted = app.advisor.decide(gm, slip.id, accept=True, note="Matches the T4 check and Dana's account.")
    out(f"  Morgan accepts #{slip.id}. That opens correction request #{accepted.correction_id}; "
        "the payment itself is unchanged until it is approved.")
    out(f"  T4 payment is still {fmt(app.payments.get(gm, result.transaction.id).amount_cents)}.")

    clock.tick(5)
    banner("8. CP4 named approval of the correction (REQ-09, REQ-10)")
    _attempt(out, "Morgan approves the correction Morgan requested",
             lambda: app.corrections.approve(gm, accepted.correction_id))
    app.corrections.approve(owner, accepted.correction_id, note="Checked against the T4 bill.")
    txn = app.payments.get(gm, result.transaction.id)
    out(f"  Pat (owner) approves. Transaction #{txn.id} is now {fmt(txn.amount_cents)}, version {txn.version}; "
        "version 1 is kept in history.")

    banner("9. Re-run: the day stays escalated until a person resolves it")
    recon = app.reconciliation.run(gm, day.isoformat())
    out(f"  Status: {recon.status.value}")
    for finding in recon.findings:
        out(f"  - {finding}")
    app.reconciliation.resolve(gm, day.isoformat(),
                               "Riley gave $20 too much change on a $50 bill at about 8pm. Recounting "
                               "change back to the guest added to the closing checklist.")
    out("  Morgan resolves it with a written explanation.")

    banner("10. The owner's weekly report (REQ-08, NFR-05)")
    out(render_cash_flow(app.reports.cash_flow(owner, START.isoformat(), day.isoformat())))

    banner("11. Audit trail for the corrected payment (REQ-10)")
    out(render_audit(app.reports.audit_trail(owner, "transaction", result.transaction.id)))
    return app


def _attempt(out, label: str, action) -> None:
    try:
        action()
        out(f"  {label}: allowed")
    except ValidationError as exc:
        kind = "WARNING (needs acknowledgement)" if exc.needs_acknowledgement_only else "BLOCKED"
        out(f"  {label}: {kind}")
        for issue in exc.issues:
            out(f"    - {issue.message}")
    except CashTrackError as exc:
        out(f"  {label}: REFUSED - {exc}")


def _quiet_day(app: CashTracker, clock: ScriptedClock, day: date, drawer_gap: int, rng: random.Random,
               gm, host, sam, dana) -> None:
    clock.set_day(day, 11)
    cash_total = 0
    for i in range(rng.randint(8, 12)):
        table, server = f"T{i % 6 + 1}", (sam, dana)[i % 2]
        clock.tick(20)
        app.floor.seat_party(host, table, server.username, party_name=f"Party {i + 1}", party_size=2,
                             channel=rng.choice(list(Channel)))
        oid = app.orders.open_order(server, table)
        for _ in range(rng.randint(2, 4)):
            desc, price = rng.choice(MENU)
            app.orders.add_item(server, oid, desc, 1, price)
        total = app.orders.present_bill(server, oid).total_cents
        method = rng.choice(["cash", "card", "card", "epay", "check"])
        app.payments.record_payment(server, oid, total, method, tip_cents=total // 5 if method == "card" else 0)
        cash_total += total if method == "cash" else 0
        app.floor.set_status(server, table, "needs_reset")
        app.floor.set_status(host, table, "open")
    app.reconciliation.record_drawer_count(host, FLOAT, FLOAT + cash_total + drawer_gap, day.isoformat())
    recon = app.reconciliation.run(gm, day.isoformat())
    if recon.status.value == "Escalated":
        app.reconciliation.resolve(gm, day.isoformat(), "Could not be traced; noted for staff meeting.")
    else:
        app.reconciliation.review(gm, day.isoformat(), "Balanced.")
