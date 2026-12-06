"""SQLite schema. Triggers enforce the rules that must hold even if someone bypasses the services:

* the audit log, transaction version history and receipts are append-only (REQ-02, REQ-10);
* a transaction can only change through an approved correction signed off by a second person (REQ-09).
"""
from __future__ import annotations

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('receptionist','server','manager','owner')),
    pin_salt        BLOB NOT NULL,
    pin_hash        BLOB NOT NULL,
    pin_iterations  INTEGER NOT NULL,
    active          INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS dining_tables (
    id                  TEXT PRIMARY KEY,
    seats               INTEGER NOT NULL CHECK (seats > 0),
    status              TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','seated','needs_reset')),
    current_seating_id  INTEGER REFERENCES seatings(id),
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS waitlist (
    id          INTEGER PRIMARY KEY,
    party_name  TEXT NOT NULL,
    party_size  INTEGER NOT NULL CHECK (party_size > 0),
    channel     TEXT NOT NULL,
    contact     TEXT,
    added_by    INTEGER NOT NULL REFERENCES users(id),
    added_at    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting','seated','left'))
);

CREATE TABLE IF NOT EXISTS seatings (
    id               INTEGER PRIMARY KEY,
    table_id         TEXT NOT NULL REFERENCES dining_tables(id),
    party_name       TEXT NOT NULL,
    party_size       INTEGER NOT NULL,
    channel          TEXT NOT NULL,
    waitlist_id      INTEGER REFERENCES waitlist(id),
    receptionist_id  INTEGER NOT NULL REFERENCES users(id),
    server_id        INTEGER NOT NULL REFERENCES users(id),
    seated_at        TEXT NOT NULL,
    business_date    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id             INTEGER PRIMARY KEY,
    seating_id     INTEGER NOT NULL REFERENCES seatings(id),
    server_id      INTEGER NOT NULL REFERENCES users(id),
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','billed','paid')),
    opened_at      TEXT NOT NULL,
    billed_at      TEXT,
    total_cents    INTEGER,
    business_date  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_items (
    id           INTEGER PRIMARY KEY,
    order_id     INTEGER NOT NULL REFERENCES orders(id),
    description  TEXT NOT NULL,
    quantity     INTEGER NOT NULL CHECK (quantity > 0),
    unit_cents   INTEGER NOT NULL CHECK (unit_cents >= 0),
    added_by     INTEGER NOT NULL REFERENCES users(id),
    added_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS corrections (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL REFERENCES transactions(id),
    field           TEXT NOT NULL,
    old_value       TEXT NOT NULL,
    new_value       TEXT NOT NULL,
    reason          TEXT NOT NULL,
    requested_by    INTEGER NOT NULL REFERENCES users(id),
    requested_at    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    decided_by      INTEGER REFERENCES users(id),
    decided_at      TEXT,
    note            TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id                  INTEGER PRIMARY KEY,
    order_id            INTEGER NOT NULL REFERENCES orders(id),
    amount_cents        INTEGER NOT NULL CHECK (amount_cents > 0),
    tip_cents           INTEGER NOT NULL DEFAULT 0 CHECK (tip_cents >= 0),
    method              TEXT NOT NULL CHECK (method IN ('cash','card','check','epay')),
    channel             TEXT NOT NULL,
    entered_by          INTEGER NOT NULL REFERENCES users(id),
    created_at          TEXT NOT NULL,
    business_date       TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,
    last_correction_id  INTEGER REFERENCES corrections(id)
);

CREATE TABLE IF NOT EXISTS transaction_versions (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL REFERENCES transactions(id),
    version         INTEGER NOT NULL,
    amount_cents    INTEGER NOT NULL,
    tip_cents       INTEGER NOT NULL,
    method          TEXT NOT NULL,
    recorded_at     TEXT NOT NULL,
    recorded_by     INTEGER NOT NULL REFERENCES users(id),
    correction_id   INTEGER REFERENCES corrections(id),
    UNIQUE (transaction_id, version)
);

CREATE TABLE IF NOT EXISTS receipts (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL UNIQUE REFERENCES transactions(id),
    table_id        TEXT NOT NULL,
    issued_at       TEXT NOT NULL,
    business_date   TEXT NOT NULL,
    amount_cents    INTEGER NOT NULL,
    body            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cash_counts (
    id                   INTEGER PRIMARY KEY,
    business_date        TEXT NOT NULL,
    opening_float_cents  INTEGER NOT NULL CHECK (opening_float_cents >= 0),
    counted_cents        INTEGER NOT NULL CHECK (counted_cents >= 0),
    counted_by           INTEGER NOT NULL REFERENCES users(id),
    counted_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reconciliations (
    id                       INTEGER PRIMARY KEY,
    business_date            TEXT NOT NULL UNIQUE,
    expected_sales_cents     INTEGER NOT NULL,
    recorded_payments_cents  INTEGER NOT NULL,
    sales_variance_cents     INTEGER NOT NULL,
    cash_recorded_cents      INTEGER NOT NULL,
    opening_float_cents      INTEGER,
    counted_cash_cents       INTEGER,
    drawer_variance_cents    INTEGER,
    findings_json            TEXT NOT NULL,
    status                   TEXT NOT NULL CHECK (status IN ('Pending','Reviewed','Escalated','Resolved')),
    run_by                   INTEGER NOT NULL REFERENCES users(id),
    updated_at               TEXT NOT NULL,
    reviewed_by              INTEGER REFERENCES users(id),
    reviewed_at              TEXT,
    note                     TEXT
);

CREATE TABLE IF NOT EXISTS outflows (
    id             INTEGER PRIMARY KEY,
    business_date  TEXT NOT NULL,
    category       TEXT NOT NULL CHECK (category IN ('payroll','vendor','rent','utilities','other')),
    amount_cents   INTEGER NOT NULL CHECK (amount_cents > 0),
    description    TEXT NOT NULL,
    entered_by     INTEGER NOT NULL REFERENCES users(id),
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS advice (
    id             INTEGER PRIMARY KEY,
    business_date  TEXT NOT NULL,
    kind           TEXT NOT NULL,
    target         TEXT NOT NULL,
    message        TEXT NOT NULL,
    confidence     REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    proposal_json  TEXT,
    status         TEXT NOT NULL DEFAULT 'suggested' CHECK (status IN ('suggested','accepted','rejected')),
    created_at     TEXT NOT NULL,
    decided_by     INTEGER REFERENCES users(id),
    decided_at     TEXT,
    note           TEXT,
    correction_id  INTEGER REFERENCES corrections(id),
    explanation    TEXT,
    explained_by   TEXT,
    UNIQUE (business_date, kind, target)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY,
    at           TEXT NOT NULL,
    actor_id     INTEGER REFERENCES users(id),
    action       TEXT NOT NULL,
    entity       TEXT NOT NULL,
    entity_id    TEXT NOT NULL,
    before_json  TEXT,
    after_json   TEXT
);

CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(business_date);
CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(business_date);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity, entity_id);

-- Append-only records -------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;

CREATE TRIGGER IF NOT EXISTS versions_no_update BEFORE UPDATE ON transaction_versions
BEGIN SELECT RAISE(ABORT, 'transaction history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS versions_no_delete BEFORE DELETE ON transaction_versions
BEGIN SELECT RAISE(ABORT, 'transaction history is append-only'); END;

CREATE TRIGGER IF NOT EXISTS receipts_no_update BEFORE UPDATE ON receipts
BEGIN SELECT RAISE(ABORT, 'issued receipts cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS receipts_no_delete BEFORE DELETE ON receipts
BEGIN SELECT RAISE(ABORT, 'issued receipts cannot be deleted'); END;

CREATE TRIGGER IF NOT EXISTS transactions_no_delete BEFORE DELETE ON transactions
BEGIN SELECT RAISE(ABORT, 'transactions cannot be deleted; request a correction instead'); END;

-- REQ-09: no change to a payment without an approved, second-person correction.
CREATE TRIGGER IF NOT EXISTS transactions_require_approved_correction
BEFORE UPDATE ON transactions
WHEN NEW.version <> OLD.version + 1
  OR NEW.order_id <> OLD.order_id
  OR NEW.entered_by <> OLD.entered_by
  OR NEW.created_at <> OLD.created_at
  OR NEW.business_date <> OLD.business_date
  OR NEW.last_correction_id IS NULL
  OR NEW.last_correction_id IS OLD.last_correction_id
  OR NOT EXISTS (
        SELECT 1 FROM corrections c
         WHERE c.id = NEW.last_correction_id
           AND c.transaction_id = OLD.id
           AND c.status = 'approved'
           AND c.decided_by IS NOT NULL
           AND c.decided_by <> c.requested_by)
BEGIN
    SELECT RAISE(ABORT, 'a payment can only change through a correction approved by a second person');
END;
"""


def connect(path: str = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    advice_columns = {r["name"] for r in conn.execute("PRAGMA table_info(advice)")}
    for column in ("explanation", "explained_by"):  # databases made before the explainer existed
        if column not in advice_columns:
            conn.execute(f"ALTER TABLE advice ADD COLUMN {column} TEXT")
    return conn
