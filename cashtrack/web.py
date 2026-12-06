"""Browser front end for the prototype: the "Staff UI" box in the reference architecture.

    python -m cashtrack serve            then open http://127.0.0.1:8000

Every screen calls the same services as the tests, so CP1 access control, CP2 validation and the
audit log behave exactly as they do there. The web layer only turns forms into service calls and
service results (or errors) into pages. It uses the standard library only and listens on
127.0.0.1, so it is reachable from this computer alone.
"""
from __future__ import annotations

import html
import json
import secrets
import webbrowser
from datetime import date, datetime, timedelta
from http import cookies
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlsplit

from .access import Permission as P
from .context import business_date
from .demo import FLOAT, MENU, ScriptedClock, _quiet_day
from .errors import CashTrackError, NotFound, ValidationError
from .models import Channel, OutflowCategory, Role, Session, TableStatus
from .money import fmt, to_cents
from .reports import _METHOD_LABEL
from .tracker import CashTracker

DEMO_ACCOUNTS = [("owner", "Pat (owner)", Role.OWNER, "4321"), ("gm", "Morgan (GM)", Role.MANAGER, "1111"),
                 ("host", "Riley (host)", Role.RECEPTIONIST, "2222"), ("sam", "Sam (server)", Role.SERVER, "3333"),
                 ("dana", "Dana (server)", Role.SERVER, "4444")]
CHANNEL_LABEL = {"in_person": "In person", "email": "Email", "phone": "Phone", "text": "Text",
                 "postal_mail": "Postal mail"}
STATUS_LABEL = {"open": "Open", "seated": "Seated", "needs_reset": "Needs reset"}


# ---- clock and seed data ---------------------------------------------------------------------
class PrototypeClock(ScriptedClock):
    """Scripted while the sample history is written, then the real time."""

    def __init__(self, live: bool = True):
        super().__init__(datetime.now())
        self.live = live

    def __call__(self) -> datetime:
        return datetime.now() if self.live else self.current


def seed(app: CashTracker, clock: PrototypeClock) -> None:
    """Staff accounts, six tables, four ordinary days of history and a waitlist for today."""
    clock.live = False
    owner = app.access.bootstrap_owner(*DEMO_ACCOUNTS[0][:2], DEMO_ACCOUNTS[0][3])
    for username, name, role, pin in DEMO_ACCOUNTS[1:]:
        app.access.create_user(owner, username, name, role, pin)
    for n in range(1, 7):
        app.floor.add_table(owner, f"T{n}", 4 if n < 5 else 6)
    staff = {u: app.access.login(u, pin) for u, _, _, pin in DEMO_ACCOUNTS}
    import random
    rng = random.Random(4010)
    today = business_date(datetime.now())
    for back, gap in [(4, 0), (3, 0), (2, -1500), (1, 0)]:  # two days ago the drawer was $15 short
        _quiet_day(app, clock, today - timedelta(days=back), gap, rng,
                   staff["gm"], staff["host"], staff["sam"], staff["dana"])
    clock.set_day(today - timedelta(days=2), 9)
    app.reports.record_outflow(staff["gm"], "vendor", 41250, "Produce delivery")
    clock.live = True
    app.floor.add_to_waitlist(staff["host"], "Garcia", 4, "phone", contact="555-0142")
    app.floor.add_to_waitlist(staff["host"], "Lee", 2, "in_person")
    app.floor.add_to_waitlist(staff["host"], "Okafor", 6, "email", contact="okafor@example.com")


# ---- small HTML helpers ----------------------------------------------------------------------
def e(value) -> str:
    return html.escape("" if value is None else str(value))


def hhmm(stamp: str | None) -> str:
    return stamp[11:16] if stamp and len(stamp) >= 16 else e(stamp)


def when(stamp: str | None) -> str:
    """'14:20' for today, 'Dec 5 14:20' for an earlier day."""
    if not stamp or len(stamp) < 16:
        return e(stamp)
    d = date.fromisoformat(stamp[:10])
    return hhmm(stamp) if d == datetime.now().date() else f"{d:%b} {d.day} {hhmm(stamp)}"


def options(pairs, selected=None) -> str:
    return "".join(f'<option value="{e(v)}"{" selected" if str(v) == str(selected) else ""}>{e(t)}</option>'
                   for v, t in pairs)


def hidden(**fields) -> str:
    return "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in fields.items())


def tag(text: str, kind: str = "") -> str:
    return f'<span class="tag {kind}">{e(text)}</span>'


def issues_box(exc: ValidationError) -> str:
    rows = "".join(f'<li class="{i.severity}"><b>{"Blocked" if i.is_error else "Check"}:</b> {e(i.message)}</li>'
                   for i in exc.issues)
    return f'<ul class="issues">{rows}</ul>'


class Response:
    def __init__(self, body: str = "", status: int = 200, headers: dict | None = None):
        self.body, self.status, self.headers = body, status, headers or {}


_UNSAFE_PATH_CHARS = (chr(92), chr(13), chr(10))  # backslash, CR, LF


def safe_path(location: str | None, default: str = "/floor") -> str:
    """Only a path inside this site: no other host ("//x", "https://x"), no "javascript:", no header breaks."""
    loc = location or ""
    if not loc.startswith("/") or loc.startswith("//") or any(c in loc for c in _UNSAFE_PATH_CHARS):
        return default
    return loc


def redirect(location: str) -> Response:
    return Response("", 303, {"Location": safe_path(location)})


# ---- the application -------------------------------------------------------------------------
class WebApp:
    def __init__(self, tracker: CashTracker):
        self.t = tracker
        self.sessions: dict[str, Session] = {}
        self.flashes: dict[str, list[tuple[str, str]]] = {}
        self.routes: dict[tuple[str, str], Callable] = {
            ("GET", "/"): self.home, ("GET", "/login"): self.login_page, ("POST", "/login"): self.login,
            ("POST", "/logout"): self.logout,
            ("GET", "/floor"): self.floor, ("GET", "/floor/board"): self.board_fragment,
            ("POST", "/waitlist"): self.add_waitlist, ("POST", "/seat"): self.seat,
            ("POST", "/table/status"): self.table_status,
            ("GET", "/table"): self.table, ("POST", "/order/open"): self.open_order,
            ("POST", "/order/item"): self.add_item, ("POST", "/order/bill"): self.present_bill,
            ("POST", "/pay"): self.pay,
            ("GET", "/payments"): self.payments, ("POST", "/correction/request"): self.request_correction,
            ("GET", "/close"): self.close, ("POST", "/close/count"): self.count_drawer,
            ("POST", "/close/run"): self.run_close, ("POST", "/close/decide"): self.decide_close,
            ("GET", "/corrections"): self.corrections, ("POST", "/correction/decide"): self.decide_correction,
            ("GET", "/advice"): self.advice, ("POST", "/advice/analyze"): self.analyze,
            ("POST", "/advice/decide"): self.decide_advice,
            ("GET", "/report"): self.report, ("POST", "/outflow"): self.add_outflow,
            ("GET", "/audit"): self.audit,
        }

    # -- dispatch ------------------------------------------------------------------------------
    def handle(self, method: str, path: str, query: dict, form: dict, cookie: str | None) -> Response:
        route = self.routes.get((method, path))
        if route is None:
            return Response(self.layout(None, "Not found", "<p>There is no such page.</p>"), 404)
        self.token = cookie if cookie in self.sessions else None
        self.user = self.sessions.get(self.token) if self.token else None
        self.q, self.f = query, form
        if self.user is None and path == "/floor/board":
            return Response("", 401)  # the board's auto-refresh must not paste a login page into the board
        if self.user is None and path not in ("/login", "/"):
            return redirect("/login")
        try:
            return route()
        except CashTrackError as exc:  # permission refusals are already in the audit log
            self.flash("error", str(exc))
            return redirect(self.f.get("back") or self.q.get("back") or "/floor")
        except (KeyError, ValueError) as exc:  # a malformed form; say so instead of dropping the connection
            self.flash("error", f"That form was incomplete ({exc}). Please try again.")
            return redirect(self.f.get("back") or "/floor")

    def flash(self, kind: str, text: str) -> None:
        if self.token:
            self.flashes.setdefault(self.token, []).append((kind, text))

    def can(self, *perms: P) -> bool:
        return self.user is not None and any(self.t.access.can(self.user, p) for p in perms)

    def money(self, name: str, required: bool = True) -> int | None:
        raw = (self.f.get(name) or "").strip()
        if not raw and not required:
            return 0
        try:
            return to_cents(raw)
        except ValueError:
            raise ValidationError([_err(f"'{raw}' is not a dollar amount.")]) from None

    # -- layout --------------------------------------------------------------------------------
    def layout(self, user: Session | None, title: str, body: str, refresh_board: bool = False) -> str:
        nav = ""
        if user:
            links = [("/floor", "Floor", (P.MANAGE_FLOOR, P.UPDATE_TABLE_STATUS)),
                     ("/payments", "Payments", (P.RECORD_PAYMENT, P.VIEW_ALL_PAYMENTS)),
                     ("/close", "Close of day", (P.COUNT_DRAWER, P.RUN_RECONCILIATION, P.VIEW_ESCALATIONS)),
                     ("/corrections", "Corrections", (P.APPROVE_CORRECTION,)),
                     ("/advice", "Advisor", (P.REVIEW_ADVICE,)),
                     ("/report", "Owner's report", (P.VIEW_REPORTS,)),
                     ("/audit", "Audit log", (P.VIEW_AUDIT,))]
            nav = "".join(f'<a href="{href}">{label}</a>' for href, label, perms in links if self.can(*perms))
            nav = (f'<nav>{nav}<span class="who">{e(user.display_name)} &middot; {e(user.role.value)}'
                   f'<form method="post" action="/logout">{hidden()}<button class="link">Sign out</button></form>'
                   f'</span></nav>')
        flashes = "".join(f'<div class="flash {k}">{e(t)}</div>' for k, t in self.flashes.pop(self.token, []))\
            if user else ""
        script = ('<script>setInterval(()=>fetch("/floor/board").then(r=>r.ok?r.text():null)'
                  '.then(h=>{if(h)document.getElementById("board").innerHTML=h}),3000)</script>'
                  if refresh_board else "")
        return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
                f'<meta name="viewport" content="width=device-width, initial-scale=1">'
                f'<title>{e(title)} - Cash Tracking</title><style>{CSS}</style></head><body>'
                f'<header><b>Restaurant Cash Tracking</b> <span class="muted">prototype</span>{nav}</header>'
                f'<main><h1>{e(title)}</h1>{flashes}{body}</main>{script}</body></html>')

    def page(self, title: str, body: str, **kw) -> Response:
        return Response(self.layout(self.user, title, body, **kw))

    # -- sign in (CP1) -------------------------------------------------------------------------
    def home(self) -> Response:
        return redirect("/floor" if self.user else "/login")

    def login_page(self, error: str = "") -> Response:
        rows = "".join(f"<tr><td><code>{u}</code></td><td>{e(n)}</td><td>{r.value}</td><td><code>{pin}</code></td></tr>"
                       for u, n, r, pin in DEMO_ACCOUNTS)
        body = (f'{f"<div class=flash-error>{e(error)}</div>" if error else ""}'
                f'<form method="post" action="/login" class="card narrow">'
                f'<label>Username <input name="username" autofocus required></label>'
                f'<label>PIN <input name="pin" type="password" inputmode="numeric" required></label>'
                f'<button>Sign in</button></form>'
                f'<h2>Demo accounts</h2><p class="muted">Sign in as different people in different browsers '
                f'(or a private window) to see each role\'s screens side by side.</p>'
                f'<table><tr><th>Username</th><th>Name</th><th>Role</th><th>PIN</th></tr>{rows}</table>')
        return Response(self.layout(None, "Sign in", body))

    def login(self) -> Response:
        try:
            session = self.t.access.login(self.f.get("username", ""), self.f.get("pin", ""))
        except CashTrackError as exc:
            return self.login_page(str(exc))
        token = secrets.token_urlsafe(24)
        self.sessions[token] = session
        start = "/floor"
        return Response("", 303, {"Location": start,
                                  "Set-Cookie": f"sid={token}; HttpOnly; SameSite=Strict; Path=/"})

    def logout(self) -> Response:
        self.sessions.pop(self.token, None)
        return Response("", 303, {"Location": "/login", "Set-Cookie": "sid=; Max-Age=0; Path=/"})

    # -- floor: table board, waitlist, seating (REQ-06, REQ-07) --------------------------------
    def board_html(self) -> str:
        cards = []
        for v in self.t.floor.board(self.user):
            actions = ""
            if v.status is TableStatus.SEATED:
                mine = self.user.role is not Role.SERVER or v.server_name == self.user.display_name
                if mine and self.can(P.TAKE_ORDERS, P.RECORD_PAYMENT):
                    actions += f'<a class="btn" href="/table?id={e(v.table_id)}">Order &amp; bill</a>'
                actions += self.status_button(v.table_id, "needs_reset", "Guests left")
            elif v.status is TableStatus.NEEDS_RESET:
                actions += self.status_button(v.table_id, "open", "Table is reset")
            cards.append(f'<div class="table {v.status.value}"><div class="tid">{e(v.table_id)} '
                         f'<span class="muted">{v.seats} seats</span></div>'
                         f'<div class="status">{STATUS_LABEL[v.status.value]}</div>'
                         f'<div>{e(v.party_name or "")}</div><div class="muted">{e(v.server_name or "")}</div>'
                         f'<div class="muted small">updated {when(v.updated_at)}</div>{actions}</div>')
        return "".join(cards)

    def status_button(self, table_id: str, status: str, label: str) -> str:
        return (f'<form method="post" action="/table/status">{hidden(table=table_id, status=status, back="/floor")}'
                f'<button class="secondary">{label}</button></form>')

    def board_fragment(self) -> Response:
        return Response(self.board_html())

    def floor(self, warning: str = "") -> Response:
        body = (f'{warning}<p class="muted">The board refreshes every 3 seconds, so a change made on another '
                f'screen appears here without reloading. {tag("REQ-06")}</p>'
                f'<div id="board" class="board">{self.board_html()}</div>')
        if self.can(P.MANAGE_FLOOR):
            waiting = self.t.floor.waitlist(self.user)
            rows = "".join(f"<tr><td>{w.party_name and e(w.party_name)}</td><td>{w.party_size}</td>"
                           f"<td>{CHANNEL_LABEL[w.channel.value]}</td><td>{e(w.contact or '')}</td>"
                           f"<td>{hhmm(w.added_at)}</td></tr>" for w in waiting)
            open_tables = [(v.table_id, f"{v.table_id} ({v.seats} seats)") for v in self.t.floor.board(self.user)
                           if v.status is TableStatus.OPEN]
            parties = [("", "Walk-in (enter below)")] + [(w.id, f"{w.party_name}, party of {w.party_size}")
                                                          for w in waiting]
            body += (
                f'<div class="cols"><section class="card"><h2>Seat a party {tag("REQ-07")}</h2>'
                f'<p class="muted">Seating hands the table to a server as one timestamped record.</p>'
                f'<form method="post" action="/seat">'
                f'<label>Table <select name="table">{options(open_tables)}</select></label>'
                f'<label>Server <select name="server">{options(self.t.floor.servers(self.user))}</select></label>'
                f'<label>Party <select name="waitlist_id">{options(parties)}</select></label>'
                f'<div class="row"><label>Walk-in name <input name="party_name"></label>'
                f'<label>Size <input name="party_size" type="number" min="1" value="2"></label></div>'
                f'<button{" disabled" if not open_tables else ""}>Seat party</button></form></section>'
                f'<section class="card"><h2>Waitlist</h2><table><tr><th>Party</th><th>Size</th><th>From</th>'
                f'<th>Contact</th><th>Added</th></tr>{rows or "<tr><td colspan=5 class=muted>Nobody waiting</td></tr>"}'
                f'</table><form method="post" action="/waitlist" class="row wrap">'
                f'<label>Name <input name="party_name" required></label>'
                f'<label>Size <input name="party_size" type="number" min="1" value="2" required></label>'
                f'<label>From <select name="channel">{options(CHANNEL_LABEL.items())}</select></label>'
                f'<label>Contact <input name="contact"></label><button class="secondary">Add</button></form>'
                f'</section></div>')
        return self.page("Floor", body, refresh_board=True)

    def add_waitlist(self) -> Response:
        self.t.floor.add_to_waitlist(self.user, self.f.get("party_name", ""), _int(self.f.get("party_size")),
                                     self.f.get("channel", "in_person"), self.f.get("contact") or None)
        self.flash("ok", f"{self.f.get('party_name')} added to the waitlist.")
        return redirect("/floor")

    def seat(self) -> Response:
        wl = self.f.get("waitlist_id")
        if wl:
            self.t.floor.seat_party(self.user, self.f["table"], self.f["server"], waitlist_id=int(wl))
        else:
            self.t.floor.seat_party(self.user, self.f.get("table", ""), self.f.get("server", ""),
                                    party_name=self.f.get("party_name"), party_size=_int(self.f.get("party_size")))
        self.flash("ok", f"Party seated at {self.f.get('table')}; the handoff was recorded.")
        return redirect("/floor")

    def table_status(self) -> Response:
        table, status = self.f.get("table", ""), self.f.get("status", "")
        try:
            self.t.floor.set_status(self.user, table, status, acknowledge_warnings=self.f.get("ack") == "1")
        except ValidationError as exc:
            if not exc.needs_acknowledgement_only:
                raise
            confirm = (f'<div class="card warn">{issues_box(exc)}<form method="post" action="/table/status">'
                       f'{hidden(table=table, status=status, ack="1", back=self.f.get("back", "/floor"))}'
                       f'<button class="danger">Release the table anyway</button> '
                       f'<a href="{e(safe_path(self.f.get("back")))}">Go back</a></form></div>')
            return self.floor(warning=confirm)
        self.flash("ok", f"Table {table.upper()} is now {STATUS_LABEL[status].lower()}.")
        return redirect(self.f.get("back") or "/floor")

    # -- order, bill and payment (REQ-01 to REQ-03, CP2) ---------------------------------------
    def table(self, problem: str = "", pay_form: dict | None = None) -> Response:
        table_id = (self.q.get("id") or self.f.get("table") or "").upper()
        view = next((v for v in self.t.floor.board(self.user) if v.table_id == table_id), None)
        if view is None:
            raise NotFound(f"There is no table {table_id}.")
        bill = self.t.orders.current_order(self.user, table_id) if view.status is TableStatus.SEATED else None
        back = f"/table?id={table_id}"
        body = (f'<p><a href="/floor">&larr; Floor</a> &middot; {e(view.party_name or "No party")} '
                f'&middot; server {e(view.server_name or "-")} &middot; {STATUS_LABEL[view.status.value]}</p>')
        if bill is None:
            if view.status is TableStatus.SEATED and self.can(P.TAKE_ORDERS):
                body += (f'<form method="post" action="/order/open">{hidden(table=table_id, back=back)}'
                         f'<button>Start the order</button></form>')
            else:
                body += '<p class="muted">No order has been started for this party.</p>'
            return self.page(f"Table {table_id}", body)

        lines = "".join(f"<tr><td>{e(l.description)}</td><td>{l.quantity}</td><td class=num>{fmt(l.unit_cents)}</td>"
                        f"<td class=num>{fmt(l.line_cents)}</td></tr>" for l in bill.lines)
        state = {"open": "Order open", "billed": "Bill presented", "paid": "Paid in full"}[bill.status]
        body += (f'<div class="cols"><section class="card"><h2>Check #{bill.order_id} {tag(state)}</h2>'
                 f'<table><tr><th>Item</th><th>Qty</th><th class=num>Each</th><th class=num>Line</th></tr>{lines}'
                 f'<tr class="total"><td colspan=3>Check total</td><td class=num>{fmt(bill.total_cents)}</td></tr>'
                 f'<tr><td colspan=3>Paid so far</td><td class=num>{fmt(bill.paid_cents)}</td></tr>'
                 f'<tr class="total"><td colspan=3>Still owed</td><td class=num>{fmt(max(bill.balance_cents, 0))}</td></tr>'
                 f'</table></section><section class="card">')
        if bill.status == "open" and self.can(P.TAKE_ORDERS):
            menu = "".join(
                f'<form method="post" action="/order/item" class="inline">'
                f'{hidden(order_id=bill.order_id, table=table_id, description=d, unit=f"{c / 100:.2f}", back=back)}'
                f'<button class="secondary">{e(d)} {fmt(c)}</button></form>' for d, c in MENU)
            body += (f'<h2>Add items</h2><div class="menu">{menu}</div>'
                     f'<form method="post" action="/order/item" class="row wrap">{hidden(order_id=bill.order_id, table=table_id, back=back)}'
                     f'<label>Other item <input name="description"></label>'
                     f'<label>Qty <input name="quantity" type="number" min="1" value="1"></label>'
                     f'<label>Price <input name="unit" placeholder="0.00"></label><button class="secondary">Add</button></form>'
                     f'<form method="post" action="/order/bill">{hidden(order_id=bill.order_id, table=table_id, back=back)}'
                     f'<button>Present the bill</button></form>'
                     f'<p class="muted">Presenting the bill fixes the total that payments are checked against.</p>')
        elif bill.status == "billed" and self.can(P.RECORD_PAYMENT):
            pf = pay_form or {}
            amount = pf.get("amount") or f"{bill.balance_cents / 100:.2f}"
            methods = "".join(
                f'<label class="radio"><input type="radio" name="method" value="{m}"'
                f'{" checked" if pf.get("method") == m else ""}> {label}</label>' for m, label in _METHOD_LABEL.items())
            body += (f'<h2>Take payment {tag("CP2")}</h2>{problem}'
                     f'<form method="post" action="/pay">{hidden(order_id=bill.order_id, table=table_id, back=back)}'
                     f'<div class="methods">{methods}</div>'
                     f'<div class="row"><label>Amount for the check <input name="amount" value="{e(amount)}"></label>'
                     f'<label>Tip <input name="tip" value="{e(pf.get("tip", ""))}" placeholder="0.00"></label></div>'
                     f'<button>Save payment</button></form>'
                     f'<p class="muted">The entry is checked before it is saved: a missing method is blocked, and an '
                     f'overpayment, partial payment or possible duplicate needs a second look.</p>')
        elif bill.status == "paid":
            body += (f'<h2>Paid in full</h2><p>The digital receipt is saved {tag("REQ-02")}.</p>'
                     + self.status_button(table_id, "needs_reset", "Guests left: mark for reset"))
        else:
            body += '<p class="muted">Waiting for the server.</p>'
        body += "</section></div>"
        return self.page(f"Table {table_id}", body)

    def open_order(self) -> Response:
        self.t.orders.open_order(self.user, self.f.get("table", ""))
        return redirect(self.f["back"])

    def add_item(self) -> Response:
        self.t.orders.add_item(self.user, int(self.f["order_id"]), self.f.get("description", ""),
                               _int(self.f.get("quantity", "1")), self.money("unit"))
        return redirect(self.f["back"])

    def present_bill(self) -> Response:
        bill = self.t.orders.present_bill(self.user, int(self.f["order_id"]))
        self.flash("ok", f"Bill presented: {fmt(bill.total_cents)}.")
        return redirect(self.f["back"])

    def pay(self) -> Response:
        form = {k: self.f.get(k, "") for k in ("amount", "tip", "method")}
        try:
            result = self.t.payments.record_payment(
                self.user, int(self.f["order_id"]), self.money("amount"), self.f.get("method") or None,
                tip_cents=self.money("tip", required=False), acknowledge_warnings=self.f.get("ack") == "1")
        except ValidationError as exc:
            box = issues_box(exc)
            if exc.needs_acknowledgement_only:
                box += (f'<form method="post" action="/pay" class="warn">'
                        f'{hidden(order_id=self.f["order_id"], table=self.f.get("table"), back=self.f.get("back"), ack="1", **form)}'
                        f'<button class="danger">I checked it: save {e(form["amount"])} anyway</button></form>'
                        f'<p class="muted">Or correct the amount below. Nothing has been saved yet.</p>')
            else:
                box += '<p class="muted">Nothing was saved. Fix the entry and try again.</p>'
            return self.table(problem=box, pay_form=form)
        self.flash("ok", "Payment saved. Receipt:\n" + result.receipt.body)
        return redirect(self.f["back"])

    # -- payments and correction requests (REQ-02, REQ-09) -------------------------------------
    def payments(self) -> Response:
        day = self.q.get("date") or self.t.ctx.today()
        txns = self.t.payments.list(self.user, day)
        rows = []
        for x in txns:
            history = ""
            if x.version > 1:
                vs = "".join(f"<li>v{v['version']}: {fmt(v['amount_cents'])} {v['method']} "
                             f"({e(v['recorded_by_name'])}, {hhmm(v['recorded_at'])})</li>"
                             for v in self.t.payments.versions(self.user, x.id))
                history = f"<details><summary>v{x.version}: history</summary><ul>{vs}</ul></details>"
            fix = ""
            if self.can(P.REQUEST_CORRECTION):
                fix = (f'<details><summary>Request a correction</summary><form method="post" action="/correction/request">'
                       f'{hidden(txn=x.id, back=f"/payments?date={day}")}'
                       f'<label>Field <select name="field">{options([("amount_cents", "Amount"), ("tip_cents", "Tip"), ("method", "Method")])}</select></label>'
                       f'<label>New value <input name="value" placeholder="e.g. 25.25 or card" required></label>'
                       f'<label>Reason <input name="reason" required></label><button class="secondary">Send for approval</button>'
                       f'</form></details>')
            rows.append(f"<tr><td>#{x.id}</td><td>{hhmm(x.created_at)}</td><td>{e(x.table_id)}</td>"
                        f"<td>{_METHOD_LABEL[x.method.value]}</td><td class=num>{fmt(x.amount_cents)}</td>"
                        f"<td class=num>{fmt(x.tip_cents)}</td><td>{e(x.entered_by)}</td>"
                        f"<td>{CHANNEL_LABEL[x.channel.value]}</td><td>{history}{fix}</td></tr>")
        scope = ("" if self.can(P.VIEW_ALL_PAYMENTS) else
                 '<p class="muted">Servers see only the payments for their own tables (NFR-01).</p>')
        body = (f'<form class="row" method="get"><label>Business day <input type="date" name="date" value="{e(day)}">'
                f'</label><button class="secondary">Show</button></form>{scope}'
                f'<table><tr><th>#</th><th>Time</th><th>Table</th><th>Method</th><th class=num>Amount</th>'
                f'<th class=num>Tip</th><th>Entered by</th><th>Source</th><th></th></tr>'
                f'{"".join(rows) or "<tr><td colspan=9 class=muted>No payments for this day.</td></tr>"}</table>'
                f'<p class="muted">A correction changes nothing until a different manager or owner approves it '
                f'{tag("CP4")}.</p>')
        return self.page("Payments", body)

    def request_correction(self) -> Response:
        field, raw = self.f.get("field", ""), self.f.get("value", "")
        value = raw.strip().lower() if field == "method" else self.money("value")
        cid = self.t.corrections.request(self.user, int(self.f["txn"]), field, value, self.f.get("reason", ""))
        self.flash("ok", f"Correction request #{cid} sent. A second person must approve it before anything changes.")
        return redirect(self.f.get("back") or "/payments")

    # -- close of day (REQ-04, REQ-05, CP3, CP4) -----------------------------------------------
    def close(self) -> Response:
        day = self.q.get("date") or self.t.ctx.today()
        back = f"/close?date={day}"
        body = (f'<form class="row" method="get"><label>Business day <input type="date" name="date" value="{e(day)}">'
                f'</label><button class="secondary">Show</button></form><div class="cols">')
        if self.can(P.COUNT_DRAWER):
            body += (f'<section class="card"><h2>1. Count the drawer</h2><form method="post" action="/close/count">'
                     f'{hidden(day=day, back=back)}<label>Starting cash <input name="float" value="{FLOAT / 100:.2f}"></label>'
                     f'<label>Counted at close <input name="counted" required></label>'
                     f'<button class="secondary">Save count</button></form></section>')
        if self.can(P.RUN_RECONCILIATION):
            body += (f'<section class="card"><h2>2. Reconcile {tag("REQ-04")}</h2><p>Compares checks billed with '
                     f'payments recorded, and the drawer with starting cash plus cash payments. Gaps over $1.00 are '
                     f'escalated.</p><form method="post" action="/close/run">{hidden(day=day, back=back)}'
                     f'<button>Run reconciliation</button></form></section>')
        body += "</div>"
        try:
            r = self.t.reconciliation.get(self.user, day)
        except NotFound:
            r = None
        if r is not None:
            kind = {"Pending": "", "Reviewed": "ok", "Escalated": "bad", "Resolved": "ok"}[r.status.value]
            findings = "".join(f"<li>{e(x)}</li>" for x in r.findings)
            drawer = "-" if r.drawer_variance_cents is None else fmt(r.drawer_variance_cents)
            body += (f'<section class="card"><h2>Result for {e(day)} {tag(r.status.value, kind)}</h2>'
                     f'<table><tr><td>Checks billed</td><td class=num>{fmt(r.expected_sales_cents)}</td></tr>'
                     f'<tr><td>Payments recorded</td><td class=num>{fmt(r.recorded_payments_cents)}</td></tr>'
                     f'<tr><td>Payments vs checks</td><td class=num>{fmt(r.sales_variance_cents)}</td></tr>'
                     f'<tr><td>Drawer over / short</td><td class=num>{drawer}</td></tr></table><ul>{findings}</ul>')
            if r.reviewed_by:
                body += f'<p class="muted">Signed off by {e(r.reviewed_by)}{": " + e(r.note) if r.note else ""}</p>'
            if r.status.value == "Pending" and self.can(P.RUN_RECONCILIATION):
                body += self.close_decision(day, "review", f"Sign off the day {tag('CP3')}", "Note (optional)", back)
            if r.status.value == "Pending" and self.can(P.COUNT_DRAWER, P.RUN_RECONCILIATION):
                body += self.close_decision(day, "escalate", "Escalate by hand", "What looks wrong?", back)
            if r.status.value == "Escalated" and self.can(P.RESOLVE_ESCALATION):
                body += self.close_decision(day, "resolve", f"Resolve with a written explanation {tag('CP4')}",
                                            "What happened, and what changes?", back)
            body += "</section>"
        if self.can(P.VIEW_ESCALATIONS):
            q = self.t.reconciliation.queue(self.user)
            rows = "".join(f'<tr><td><a href="/close?date={x.business_date}">{x.business_date}</a></td>'
                           f'<td class=num>{fmt(x.sales_variance_cents)}</td>'
                           f'<td class=num>{fmt(x.drawer_variance_cents or 0)}</td></tr>' for x in q)
            body += (f'<section class="card"><h2>Escalation queue {tag("REQ-05")}</h2><p class="muted">Seen by the '
                     f'receptionist and the manager. A day leaves the queue only when a named person resolves it.</p>'
                     f'<table><tr><th>Day</th><th class=num>Payments vs checks</th><th class=num>Drawer</th></tr>'
                     f'{rows or "<tr><td colspan=3 class=muted>Nothing is escalated.</td></tr>"}</table></section>')
        return self.page("Close of day", body)

    def close_decision(self, day, action, title, placeholder, back) -> str:
        return (f'<form method="post" action="/close/decide" class="row wrap">{hidden(day=day, action=action, back=back)}'
                f'<label class="grow">{title}<input name="note" placeholder="{e(placeholder)}"></label>'
                f'<button class="{"danger" if action == "escalate" else ""}">{action.capitalize()}</button></form>')

    def count_drawer(self) -> Response:
        self.t.reconciliation.record_drawer_count(self.user, self.money("float"), self.money("counted"), self.f["day"])
        self.flash("ok", "Drawer count saved.")
        return redirect(self.f["back"])

    def run_close(self) -> Response:
        r = self.t.reconciliation.run(self.user, self.f["day"])
        self.flash("ok" if r.status.value == "Pending" else "error",
                   f"Reconciliation run: {r.status.value}." + (" A manager must sign it off." if r.status.value == "Pending" else ""))
        return redirect(self.f["back"])

    def decide_close(self) -> Response:
        action, day, note = self.f.get("action"), self.f["day"], self.f.get("note", "")
        r = {"review": self.t.reconciliation.review, "escalate": self.t.reconciliation.escalate,
             "resolve": self.t.reconciliation.resolve}[action](self.user, day, note)
        self.flash("ok", f"{day} is now {r.status.value}.")
        return redirect(self.f["back"])

    # -- corrections (CP4) ---------------------------------------------------------------------
    def corrections(self) -> Response:
        rows = ""
        for c in self.t.corrections.pending(self.user):
            old, new = (c.old_value, c.new_value) if c.field == "method" else (fmt(int(c.old_value)), fmt(int(c.new_value)))
            rows += (f'<div class="card"><h2>Request #{c.id}: transaction #{c.transaction_id}</h2>'
                     f'<p><b>{e(c.field.replace("_cents", ""))}</b>: {e(old)} &rarr; <b>{e(new)}</b></p>'
                     f'<p>{e(c.reason)}</p><p class="muted">Requested by {e(c.requested_by)} at {hhmm(c.requested_at)}</p>'
                     f'<form method="post" action="/correction/decide" class="row wrap">{hidden(id=c.id, back="/corrections")}'
                     f'<label class="grow">Note <input name="note" placeholder="Required to reject"></label>'
                     f'<button name="decision" value="approve">Approve</button>'
                     f'<button name="decision" value="reject" class="danger">Reject</button></form></div>')
        body = (f'<p class="muted">The person who asked for a change cannot approve it. The database refuses any '
                f'payment edit that skips this step {tag("REQ-09")}.</p>'
                + (rows or '<p class="muted">No corrections are waiting.</p>'))
        return self.page("Corrections waiting for approval", body)

    def decide_correction(self) -> Response:
        cid, note = int(self.f["id"]), self.f.get("note", "")
        if self.f.get("decision") == "approve":
            self.t.corrections.approve(self.user, cid, note)
            self.flash("ok", f"Correction #{cid} approved. The old version is kept in the history.")
        else:
            self.t.corrections.reject(self.user, cid, note)
            self.flash("ok", f"Correction #{cid} rejected.")
        return redirect("/corrections")

    # -- advisor (NFR-07, CP5) -----------------------------------------------------------------
    def advice(self) -> Response:
        day = self.q.get("date") or self.t.ctx.today()
        cards = ""
        for a in self.t.advisor.pending(self.user):
            level = a.confidence_label.split()[0]
            cards += (f'<div class="card"><h2>{e(a.kind.replace("_", " ").capitalize())} '
                      f'{tag("confidence " + a.confidence_label, {"high": "ok", "medium": "", "low": "bad"}[level])}</h2>'
                      f'<p>{e(a.message)}</p>'
                      + (f'<p class="muted"><b>In plain words</b> (written by {e(a.explained_by)}; check it against '
                         f'the finding above): {e(a.explanation)}</p>' if a.explanation else '')
                      + f'<form method="post" action="/advice/decide" class="row wrap">'
                      f'{hidden(id=a.id)}<label class="grow">Note <input name="note"></label>'
                      f'<button name="decision" value="accept">Accept</button>'
                      f'<button name="decision" value="reject" class="secondary">Reject</button></form></div>')
        body = (f'<p class="muted">Findings come from anomaly rules and a statistical forecast; when the language model is '
                f'turned on, it adds a plain-words explanation. Accepting a suggested fix only '
                f'opens a correction request, which still needs a second person {tag("CP5")} {tag("NFR-07")}.</p>'
                f'<form method="post" action="/advice/analyze" class="row"><label>Business day '
                f'<input type="date" name="day" value="{e(day)}"></label><button>Look for problems</button></form>'
                + (cards or '<p class="muted">No suggestions are waiting.</p>'))
        return self.page("Advisor", body)

    def analyze(self) -> Response:
        found = self.t.advisor.analyze(self.user, self.f.get("day") or None)
        self.flash("ok", f"{len(found)} suggestion(s) for {self.f.get('day')}.")
        return redirect("/advice")

    def decide_advice(self) -> Response:
        a = self.t.advisor.decide(self.user, int(self.f["id"]), self.f.get("decision") == "accept", self.f.get("note", ""))
        extra = f" Correction request #{a.correction_id} is waiting for a second person." if a.correction_id else ""
        self.flash("ok", f"Suggestion {a.status}.{extra}")
        return redirect("/advice")

    # -- owner's report (REQ-08, NFR-05) -------------------------------------------------------
    def report(self) -> Response:
        end = self.q.get("end") or self.t.ctx.today()
        start = self.q.get("start") or (date.fromisoformat(end) - timedelta(days=6)).isoformat()
        r = self.t.reports.cash_flow(self.user, start, end)
        summary = "".join(f"<li>{e(s)}</li>" for s in r.summary)
        money_in = "".join(f"<tr><td>{_METHOD_LABEL[m]}</td><td class=num>{fmt(c)}</td></tr>"
                           for m, c in r.inflows_by_method.items())
        money_out = "".join(f"<tr><td>{c.capitalize()}</td><td class=num>{fmt(v)}</td></tr>"
                            for c, v in r.outflows_by_category.items() if v)
        days = "".join(f"<tr><td>{d.business_date}</td><td class=num>{fmt(d.inflow_cents)}</td>"
                       f"<td class=num>{fmt(d.outflow_cents)}</td><td class=num>"
                       f"{'-' if d.drawer_variance_cents is None else fmt(d.drawer_variance_cents)}</td>"
                       f"<td>{e(d.status)}</td></tr>" for d in r.days)
        body = (f'<form class="row" method="get"><label>From <input type="date" name="start" value="{e(start)}"></label>'
                f'<label>To <input type="date" name="end" value="{e(end)}"></label><button class="secondary">Show</button></form>'
                f'<section class="card"><h2>{tag(r.label.upper(), "ok" if r.label == "Final" else "bad")} '
                f'Cash position</h2><ul class="summary">{summary}</ul></section><div class="cols">'
                f'<section class="card"><h2>Money in</h2><table>{money_in}<tr class=total><td>Total in</td>'
                f'<td class=num>{fmt(r.total_in)}</td></tr></table></section>'
                f'<section class="card"><h2>Money out</h2><table>{money_out}<tr class=total><td>Total out</td>'
                f'<td class=num>{fmt(r.total_out)}</td></tr><tr class=total><td>Net change</td>'
                f'<td class=num>{fmt(r.net)}</td></tr></table></section></div>'
                f'<section class="card"><h2>Day by day</h2><table><tr><th>Day</th><th class=num>In</th>'
                f'<th class=num>Out</th><th class=num>Drawer</th><th>Status</th></tr>{days}</table></section>')
        if self.can(P.RECORD_OUTFLOW):
            body += (f'<section class="card"><h2>Record money paid out</h2><form method="post" action="/outflow" '
                     f'class="row wrap">{hidden(back=f"/report?start={start}&end={end}")}'
                     f'<label>Category <select name="category">{options((c.value, c.value.capitalize()) for c in OutflowCategory)}</select></label>'
                     f'<label>Amount <input name="amount" required></label>'
                     f'<label class="grow">What for <input name="description" required></label>'
                     f'<label>Day <input type="date" name="day" value="{e(self.t.ctx.today())}"></label>'
                     f'<button class="secondary">Save</button></form></section>')
        return self.page("Owner's report", body)

    def add_outflow(self) -> Response:
        self.t.reports.record_outflow(self.user, self.f.get("category", "other"), self.money("amount"),
                                      self.f.get("description", ""), self.f.get("day") or None)
        self.flash("ok", "Money out recorded.")
        return redirect(self.f.get("back") or "/report")

    # -- audit log (REQ-10) --------------------------------------------------------------------
    def audit(self) -> Response:
        action = self.q.get("action") or None
        entries = self.t.reports.audit_trail(self.user, action=action)[-200:][::-1]
        actions = sorted({x.action for x in self.t.reports.audit_trail(self.user)})
        rows = "".join(
            f"<tr><td>{e(x.at.replace('T', ' '))}</td><td>{e(x.actor or '-')}</td><td>{e(x.action)}</td>"
            f"<td>{e(x.entity)} {e(x.entity_id)}</td><td class=small>{e(_change(x.before, x.after))}</td></tr>"
            for x in entries)
        body = (f'<form class="row" method="get"><label>Action <select name="action">'
                f'{options([("", "All")] + [(a, a) for a in actions], action)}</select></label>'
                f'<button class="secondary">Filter</button></form><p class="muted">Newest first. Entries cannot be '
                f'edited or deleted, even directly in the database.</p>'
                f'<table><tr><th>When</th><th>Who</th><th>Action</th><th>Record</th><th>Change</th></tr>{rows}</table>')
        return self.page("Audit log", body)


def _int(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _err(message: str):
    from .errors import error
    return error("invalid_input", message)


def _change(before, after) -> str:
    if before:
        return f"{json.dumps(before)} -> {json.dumps(after or {})}"
    return json.dumps(after) if after else ""


# ---- HTTP plumbing ---------------------------------------------------------------------------
def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        def _respond(self, method: str) -> None:
            url = urlsplit(self.path)
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            form = {}
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                form = {k: v[-1] for k, v in parse_qs(self.rfile.read(length).decode(), keep_blank_values=True).items()}
            jar = cookies.SimpleCookie(self.headers.get("Cookie") or "")
            res = app.handle(method, url.path, query, form, jar["sid"].value if "sid" in jar else None)
            body = res.body.encode()
            self.send_response(res.status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in res.headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            self._respond("GET")

        def do_POST(self):  # noqa: N802
            self._respond("POST")

        def log_message(self, fmt_, *args):  # keep the console quiet apart from errors
            pass

    return Handler


def serve(db_path: str, port: int = 8000, open_browser: bool = True) -> None:
    clock = PrototypeClock()
    tracker = CashTracker(db_path, clock=clock)
    if not tracker.access.has_users():
        print("New database: adding staff accounts, six tables and four days of sample history...")
        seed(tracker, clock)
    server = HTTPServer(("127.0.0.1", port), make_handler(WebApp(tracker)))
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Cash tracking prototype running at {url}  (database: {db_path})")
    print("Sign in as owner/4321, gm/1111, host/2222, sam/3333 or dana/4444. Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        tracker.close()


CSS = """
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,"Segoe UI",Arial,sans-serif;color:#1f1f1f;background:#f6f5f2}
header{background:#1f3864;color:#fff;padding:10px 20px;display:flex;flex-wrap:wrap;align-items:center;gap:6px 18px}
header .muted{color:#b8c4dc}nav{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:center;flex:1}
nav a{color:#fff;text-decoration:none;padding:4px 2px;border-bottom:2px solid transparent}nav a:hover{border-color:#fff}
.who{margin-left:auto;display:flex;gap:10px;align-items:center;color:#dde4f2}.who form{margin:0}
main{max-width:1180px;margin:0 auto;padding:16px 20px 60px}h1{font-size:24px;margin:8px 0 14px}h2{font-size:17px;margin:0 0 10px}
.card{background:#fff;border:1px solid #ddd8cc;border-radius:10px;padding:14px 16px;margin:0 0 14px}
.narrow{max-width:360px}.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:14px}
.cols>.card{margin:0}label{display:block;margin:0 0 10px;font-weight:600;font-size:13px;color:#444}
input,select{display:block;width:100%;margin-top:3px;padding:8px 9px;font:inherit;border:1px solid #bbb;border-radius:6px;background:#fff}
.row{display:flex;gap:10px;align-items:flex-end}.row label{flex:1}.row.wrap{flex-wrap:wrap}.row .grow{flex:3;min-width:220px}
button,.btn{display:inline-block;padding:9px 16px;font:inherit;font-weight:600;border:0;border-radius:7px;background:#2f5496;color:#fff;cursor:pointer;text-decoration:none;margin:0 0 10px}
button.secondary,.btn.secondary{background:#e8e6fa;color:#2d2370}button.danger{background:#c0392b}button:disabled{opacity:.45;cursor:default}
button.link{background:none;color:#dde4f2;padding:0;margin:0;text-decoration:underline;font-weight:400}
table{width:100%;border-collapse:collapse;margin:0 0 10px;background:#fff}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #eee;vertical-align:top}
th{font-size:13px;color:#555}.num{text-align:right;white-space:nowrap}tr.total td{font-weight:700;border-top:2px solid #ccc}
.muted{color:#666}.small{font-size:12px}code{background:#eee;padding:1px 5px;border-radius:4px}
.board{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin:0 0 18px}
.table{background:#fff;border:2px solid #ccc;border-radius:12px;padding:10px 12px;min-height:150px}.table form{margin:6px 0 0}
.table .btn,.table button{margin:6px 0 0;padding:6px 10px;font-size:13px}.tid{font-weight:700;font-size:18px}.status{font-weight:700;margin:2px 0 4px}
.table.open{border-color:#2e7d4f}.table.open .status{color:#2e7d4f}.table.seated{border-color:#2f5496}.table.seated .status{color:#2f5496}
.table.needs_reset{border-color:#b5651d;background:#fff8ef}.table.needs_reset .status{color:#b5651d}
.flash{padding:10px 14px;border-radius:8px;margin:0 0 12px;white-space:pre-wrap;font-family:inherit}
.flash.ok{background:#e3f2e6;border:1px solid #9fcfab}.flash.error,.flash-error{background:#fbe3e0;border:1px solid #e3a8a1;padding:10px 14px;border-radius:8px;margin:0 0 12px}
.issues{list-style:none;padding:0;margin:0 0 10px}.issues li{padding:8px 12px;border-radius:7px;margin:0 0 6px}
.issues .error{background:#fbe3e0;border:1px solid #e3a8a1}.issues .warning{background:#fff4dc;border:1px solid #e6c27a}
.card.warn{border-color:#e6c27a;background:#fffaf0}.tag{display:inline-block;font-size:11px;font-weight:700;padding:2px 7px;border-radius:10px;background:#e8e6fa;color:#2d2370;vertical-align:middle}
.tag.ok{background:#dcefe0;color:#1d5c36}.tag.bad{background:#fbe3e0;color:#a93226}.summary li{margin:0 0 4px}
.menu{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}.menu form{margin:0}.menu button{margin:0;padding:7px 10px;font-size:13px}
.inline{display:inline}.methods{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 10px}
.radio{display:flex;align-items:center;gap:6px;border:1px solid #bbb;border-radius:7px;padding:8px 12px;font-size:15px;margin:0}
.radio input{width:auto;margin:0}details{margin:2px 0}summary{cursor:pointer;color:#2f5496;font-size:13px}
details form{margin:8px 0;padding:10px;background:#faf9f6;border-radius:8px}
"""
