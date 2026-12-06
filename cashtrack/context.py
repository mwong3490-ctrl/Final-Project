"""Shared state handed to every service: the database connection, the clock, and the audit writer."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any, Callable

from .models import AuditEntry

# The business day runs from 4 am to 4 am. The restaurant closes at 11 pm, so a drawer counted
# or a day reconciled at 00:30 still belongs to the day that was just served, not the next one.
BUSINESS_DAY_STARTS_HOUR = 4


def business_date(moment: datetime) -> date:
    return (moment - timedelta(hours=BUSINESS_DAY_STARTS_HOUR)).date()


class Context:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime]):
        self.conn = conn
        self.clock = clock

    def now(self) -> datetime:
        return self.clock()

    def stamp(self) -> str:
        return self.now().isoformat(timespec="seconds")

    def today(self) -> str:
        """The current business day (see BUSINESS_DAY_STARTS_HOUR), used wherever a date is left out."""
        return business_date(self.now()).isoformat()

    def audit(self, actor_id: int | None, action: str, entity: str, entity_id: Any,
              before: dict | None = None, after: dict | None = None) -> None:
        """Append one audit entry (REQ-10). Call inside the same `with conn:` block as the change."""
        self.conn.execute(
            "INSERT INTO audit_log (at, actor_id, action, entity, entity_id, before_json, after_json)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self.stamp(), actor_id, action, entity, str(entity_id),
             _dump(before), _dump(after)),
        )

    def audit_entries(self, entity: str | None = None, entity_id: Any = None,
                      action: str | None = None) -> list[AuditEntry]:
        sql = ("SELECT a.*, u.display_name AS actor FROM audit_log a"
               " LEFT JOIN users u ON u.id = a.actor_id WHERE 1=1")
        args: list[Any] = []
        if entity is not None:
            sql += " AND a.entity = ?"
            args.append(entity)
        if entity_id is not None:
            sql += " AND a.entity_id = ?"
            args.append(str(entity_id))
        if action is not None:
            sql += " AND a.action = ?"
            args.append(action)
        sql += " ORDER BY a.id"
        return [
            AuditEntry(r["id"], r["at"], r["actor"], r["action"], r["entity"], r["entity_id"],
                       _load(r["before_json"]), _load(r["after_json"]))
            for r in self.conn.execute(sql, args)
        ]


def _dump(value: dict | None) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True, default=str)


def _load(text: str | None) -> dict | None:
    return None if text is None else json.loads(text)
