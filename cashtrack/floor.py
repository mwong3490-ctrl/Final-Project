"""Table board, waitlist and the receptionist-to-server handoff (REQ-06, REQ-07)."""
from __future__ import annotations

from .access import AccessControl, Permission
from .context import Context
from .errors import InvalidTransition, NotFound, ValidationError, error, warning
from .models import Channel, Handoff, Role, Session, TableStatus, TableView, WaitlistEntry
from .money import fmt
from .orders import balance_due

_ALLOWED = {
    TableStatus.SEATED: {TableStatus.NEEDS_RESET},
    TableStatus.NEEDS_RESET: {TableStatus.OPEN},
}


class FloorService:
    def __init__(self, ctx: Context, access: AccessControl):
        self.ctx = ctx
        self.access = access

    def add_table(self, session: Session, table_id: str, seats: int) -> None:
        self.access.require(session, Permission.ADMIN)
        table_id = (table_id or "").strip().upper()
        issues = []
        if not table_id:
            issues.append(error("missing_table_id", "Give the table a name, such as T1."))
        if not isinstance(seats, int) or seats < 1:
            issues.append(error("invalid_seats", "A table needs at least one seat."))
        if table_id and self.ctx.conn.execute("SELECT 1 FROM dining_tables WHERE id = ?", (table_id,)).fetchone():
            issues.append(error("duplicate_table", f"Table {table_id} already exists."))
        if issues:
            raise ValidationError(issues)
        with self.ctx.conn:
            self.ctx.conn.execute("INSERT INTO dining_tables (id, seats, updated_at) VALUES (?, ?, ?)",
                                  (table_id, seats, self.ctx.stamp()))
            self.ctx.audit(session.user_id, "table_added", "table", table_id, after={"seats": seats})

    def board(self, session: Session) -> list[TableView]:
        """REQ-06: the receptionist's live view of every table. Reads straight from the database."""
        self.access.require(session, Permission.MANAGE_FLOOR, Permission.UPDATE_TABLE_STATUS)
        rows = self.ctx.conn.execute(
            "SELECT t.id, t.seats, t.status, t.updated_at, s.party_name, u.display_name AS server_name"
            " FROM dining_tables t LEFT JOIN seatings s ON s.id = t.current_seating_id"
            " LEFT JOIN users u ON u.id = s.server_id ORDER BY t.id"
        )
        return [TableView(r["id"], r["seats"], TableStatus(r["status"]), r["party_name"],
                          r["server_name"], r["updated_at"]) for r in rows]

    # -- waitlist -----------------------------------------------------------------
    def add_to_waitlist(self, session: Session, party_name: str, party_size: int,
                        channel: Channel | str = Channel.IN_PERSON, contact: str | None = None) -> int:
        self.access.require(session, Permission.MANAGE_FLOOR)
        channel = Channel(channel)
        issues = []
        if not (party_name or "").strip():
            issues.append(error("missing_party_name", "Enter a name for the party."))
        if not isinstance(party_size, int) or party_size < 1:
            issues.append(error("invalid_party_size", "Party size must be at least 1."))
        if issues:
            raise ValidationError(issues)
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO waitlist (party_name, party_size, channel, contact, added_by, added_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (party_name.strip(), party_size, channel.value, contact, session.user_id, self.ctx.stamp()),
            )
            # Contact details are deliberately left out of the audit log (NFR-01).
            self.ctx.audit(session.user_id, "waitlist_added", "waitlist", cur.lastrowid,
                           after={"party": party_name.strip(), "size": party_size, "channel": channel.value})
        return cur.lastrowid

    def waitlist(self, session: Session) -> list[WaitlistEntry]:
        self.access.require(session, Permission.MANAGE_FLOOR, Permission.UPDATE_TABLE_STATUS)
        show_contact = self.access.can(session, Permission.VIEW_GUEST_CONTACT)
        rows = self.ctx.conn.execute("SELECT * FROM waitlist WHERE status = 'waiting' ORDER BY added_at, id")
        return [WaitlistEntry(r["id"], r["party_name"], r["party_size"], Channel(r["channel"]),
                              r["contact"] if show_contact else None, r["added_at"], r["status"]) for r in rows]

    # -- seating / handoff ---------------------------------------------------------
    def seat_party(self, session: Session, table_id: str, server_username: str, *,
                   waitlist_id: int | None = None, party_name: str | None = None,
                   party_size: int | None = None, channel: Channel | str = Channel.IN_PERSON) -> int:
        """Seat a party and hand the table to a server, as one timestamped event (REQ-07)."""
        self.access.require(session, Permission.MANAGE_FLOOR)
        table_id = table_id.strip().upper()
        table = self._table(table_id)
        issues = []
        if table["status"] != TableStatus.OPEN.value:
            issues.append(error("table_not_open", f"Table {table_id} is {_label(table['status'])}, not open."))
        server = self.access.find_user(server_username)
        if server is None or Role(server["role"]) is Role.RECEPTIONIST:
            issues.append(error("unknown_server", f"'{server_username}' is not an active server."))
        if waitlist_id is not None:
            entry = self.ctx.conn.execute("SELECT * FROM waitlist WHERE id = ?", (waitlist_id,)).fetchone()
            if entry is None or entry["status"] != "waiting":
                raise ValidationError([error("not_waiting", f"Waitlist entry #{waitlist_id} is not waiting.")])
            party_name, party_size, channel = entry["party_name"], entry["party_size"], entry["channel"]
        channel = Channel(channel)
        if not (party_name or "").strip() or not isinstance(party_size, int) or party_size < 1:
            issues.append(error("missing_party", "Enter the party's name and size, or choose a waitlist entry."))
        elif party_size > table["seats"]:
            issues.append(error("party_too_large",
                                f"Table {table_id} seats {table['seats']}; a party of {party_size} needs a bigger table."))
        if issues:
            raise ValidationError(issues)
        now = self.ctx.stamp()
        with self.ctx.conn:
            cur = self.ctx.conn.execute(
                "INSERT INTO seatings (table_id, party_name, party_size, channel, waitlist_id,"
                " receptionist_id, server_id, seated_at, business_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (table_id, party_name.strip(), party_size, channel.value, waitlist_id,
                 session.user_id, server["id"], now, self.ctx.today()),
            )
            self.ctx.conn.execute(
                "UPDATE dining_tables SET status = 'seated', current_seating_id = ?, updated_at = ? WHERE id = ?",
                (cur.lastrowid, now, table_id),
            )
            if waitlist_id is not None:
                self.ctx.conn.execute("UPDATE waitlist SET status = 'seated' WHERE id = ?", (waitlist_id,))
            self.ctx.audit(session.user_id, "party_seated", "table", table_id,
                           before={"status": table["status"]},
                           after={"status": "seated", "seating_id": cur.lastrowid, "party": party_name.strip(),
                                  "server": server["display_name"], "channel": channel.value})
        return cur.lastrowid

    def set_status(self, session: Session, table_id: str, status: TableStatus | str,
                   acknowledge_warnings: bool = False) -> None:
        """Seated -> needs reset (party left) -> open (table reset)."""
        self.access.require(session, Permission.UPDATE_TABLE_STATUS)
        table_id = table_id.strip().upper()
        status = TableStatus(status)
        table = self._table(table_id)
        current = TableStatus(table["status"])
        if status not in _ALLOWED.get(current, set()):
            raise InvalidTransition(f"Table {table_id} cannot go from {_label(current.value)} to {_label(status.value)}.")
        issues = []
        if status is TableStatus.NEEDS_RESET:
            for order in self.ctx.conn.execute(
                    "SELECT id FROM orders WHERE seating_id = ? AND status != 'paid'", (table["current_seating_id"],)):
                owed = balance_due(self.ctx.conn, order["id"])
                if owed > 0:
                    issues.append(warning("unpaid_check",
                                          f"Table {table_id} still owes {fmt(owed)} on order #{order['id']}."))
        if issues and not acknowledge_warnings:
            raise ValidationError(issues)
        with self.ctx.conn:
            self.ctx.conn.execute(
                "UPDATE dining_tables SET status = ?, updated_at = ?,"
                " current_seating_id = CASE WHEN ? = 'open' THEN NULL ELSE current_seating_id END WHERE id = ?",
                (status.value, self.ctx.stamp(), status.value, table_id),
            )
            self.ctx.audit(session.user_id, "table_status_changed", "table", table_id,
                           before={"status": current.value},
                           after={"status": status.value, "acknowledged": [i.code for i in issues]})

    def servers(self, session: Session) -> list[tuple[str, str]]:
        """(username, display name) of every active server, for the receptionist's seating form."""
        self.access.require(session, Permission.MANAGE_FLOOR)
        return [(r["username"], r["display_name"]) for r in self.ctx.conn.execute(
            "SELECT username, display_name FROM users WHERE role = ? AND active = 1 ORDER BY display_name",
            (Role.SERVER.value,))]

    def handoffs(self, session: Session, business_date: str | None = None) -> list[Handoff]:
        self.access.require(session, Permission.MANAGE_FLOOR, Permission.VIEW_AUDIT)
        rows = self.ctx.conn.execute(
            "SELECT s.*, r.display_name AS receptionist, v.display_name AS server FROM seatings s"
            " JOIN users r ON r.id = s.receptionist_id JOIN users v ON v.id = s.server_id"
            " WHERE s.business_date = ? ORDER BY s.seated_at, s.id",
            (business_date or self.ctx.today(),),
        )
        return [Handoff(r["id"], r["table_id"], r["party_name"], r["party_size"], Channel(r["channel"]),
                        r["receptionist"], r["server"], r["seated_at"]) for r in rows]

    def _table(self, table_id: str):
        row = self.ctx.conn.execute("SELECT * FROM dining_tables WHERE id = ?", (table_id,)).fetchone()
        if row is None:
            raise NotFound(f"There is no table {table_id}.")
        return row


def _label(status: str) -> str:
    return status.replace("_", " ")
