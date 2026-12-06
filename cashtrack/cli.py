"""Command-line entry point.

    python -m cashtrack demo                    run the narrated demo in memory
    python -m cashtrack demo --db demo.db       ...and keep the database to explore
    python -m cashtrack serve                   run the browser prototype at http://127.0.0.1:8000
    python -m cashtrack init --db shop.db --owner pat --name "Pat Owner"
    python -m cashtrack board  --db shop.db --user host
    python -m cashtrack queue  --db shop.db --user host
    python -m cashtrack report --db shop.db --user pat --start 2026-11-30 --end 2026-12-06
    python -m cashtrack audit  --db shop.db --user pat [--limit 30]

PINs are asked for at the prompt unless --pin is given.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from datetime import datetime, timedelta

from .context import business_date
from .errors import CashTrackError
from .money import fmt
from .reports import render_audit, render_cash_flow
from .tracker import CashTracker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cashtrack", description="Restaurant cash tracking prototype")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="run the narrated end-to-end demo")
    demo.add_argument("--db", default=":memory:")

    serve = sub.add_parser("serve", help="run the browser prototype (creates and fills a sample database)")
    serve.add_argument("--db", default="cashtrack.db")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--no-browser", action="store_true", help="do not open a browser window")

    init = sub.add_parser("init", help="create a database and its first owner account")
    init.add_argument("--db", required=True)
    init.add_argument("--owner", required=True)
    init.add_argument("--name", required=True)

    for name, text in [("board", "show the live table board"), ("queue", "show the escalation queue"),
                       ("report", "show a cash-flow report"), ("audit", "show the audit log")]:
        p = sub.add_parser(name, help=text)
        p.add_argument("--db", required=True)
        p.add_argument("--user", required=True)
        p.add_argument("--pin")
        if name == "report":
            today = business_date(datetime.now())
            p.add_argument("--start", default=(today - timedelta(days=6)).isoformat())
            p.add_argument("--end", default=today.isoformat())
        if name == "audit":
            p.add_argument("--limit", type=int, default=30)

    args = parser.parse_args(argv)
    try:
        return _run(args)
    except CashTrackError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _run(args) -> int:
    exists = args.db is not None and os.path.exists(args.db)
    if args.command == "demo" and exists:
        print(f"Error: {args.db} already exists. Delete it or choose another --db for a fresh demo.", file=sys.stderr)
        return 1
    if args.command == "serve":
        from .web import serve
        serve(args.db, args.port, open_browser=not args.no_browser)
        return 0
    if args.command not in ("demo", "init") and not exists:
        print(f"Error: there is no database at {args.db}. Check the path, or create one with 'init'.",
              file=sys.stderr)
        return 1
    if args.command == "demo":
        run_demo = __import__("cashtrack.demo", fromlist=["run_demo"]).run_demo
        run_demo(args.db).close()
        return 0
    with CashTracker(args.db) as app:
        if args.command == "init":
            pin = getpass.getpass("Choose a 4-8 digit PIN: ")
            app.access.bootstrap_owner(args.owner, args.name, pin)
            print(f"Created {args.db} with owner '{args.owner}'.")
            return 0
        session = app.access.login(args.user, args.pin or getpass.getpass("PIN: "))
        if args.command == "board":
            for t in app.floor.board(session):
                print(f"{t.table_id:<5}{t.status.value:<13}{t.party_name or '':<16}{t.server_name or ''}")
        elif args.command == "queue":
            items = app.reconciliation.queue(session)
            if not items:
                print("Nothing is escalated.")
            for r in items:
                print(f"{r.business_date}  payments vs checks {fmt(r.sales_variance_cents)}  "
                      f"drawer {fmt(r.drawer_variance_cents or 0)}")
                for f in r.findings:
                    print(f"    - {f}")
        elif args.command == "report":
            print(render_cash_flow(app.reports.cash_flow(session, args.start, args.end)))
        elif args.command == "audit":
            print(render_audit(app.reports.audit_trail(session)[-args.limit:]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
