"""SQLite persistence and the audit store.

Design notes
------------
* **One shared connection.** The previous implementation opened a fresh
  connection (and re-ran `PRAGMA journal_mode`) for every insert, which meant
  ~6 connections per payment — several hundred per batch. A single long-lived
  connection in WAL mode removes that cost entirely; `aiosqlite` serialises
  operations onto its own worker thread, and `write()` adds a lock so an
  execute/commit pair is atomic against concurrent writers.
* **Indexes.** Every read path in `main.py` filters or groups by `batch_id`,
  `payment_id`, `strategy` or `scheduled_for`; each has a covering index.
* **Idempotent schema.** `init_db()` creates tables, adds any column
  introduced after the first release, and builds indexes on every run, so an
  existing `aviato.db` upgrades in place instead of needing to be deleted.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from typing import AsyncIterator, Optional

import aiosqlite

from config import DB_PATH

_conn: Optional[aiosqlite.Connection] = None
_write_lock = asyncio.Lock()

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS audit_log (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        payment_id   TEXT NOT NULL,
        batch_id     TEXT,
        action       TEXT NOT NULL,
        decision     TEXT,
        outcome      TEXT,
        details      TEXT,
        timestamp    TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recovery_results (
        id                    INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id              TEXT NOT NULL,
        payment_id            TEXT NOT NULL,
        failure_class         TEXT,
        strategy              TEXT,
        recovered             INTEGER NOT NULL DEFAULT 0,
        confirmed             INTEGER NOT NULL DEFAULT 0,
        settlement_status     TEXT NOT NULL DEFAULT 'pending',
        -- `amount` is money placed into recovery (0 for a hand-off);
        -- `original_amount` is always the payment's face value, so the
        -- merchant queue can show what is actually at stake.
        amount                INTEGER NOT NULL DEFAULT 0,
        original_amount       INTEGER NOT NULL DEFAULT 0,
        confirmed_amount      INTEGER NOT NULL DEFAULT 0,
        method                TEXT,
        retry_count           INTEGER NOT NULL DEFAULT 0,
        razorpay_entity_id    TEXT,
        razorpay_reference_id TEXT,
        block_reason          TEXT,
        block_rule            TEXT,
        simulated             INTEGER NOT NULL DEFAULT 0,
        resolved              INTEGER NOT NULL DEFAULT 0,
        resolution_note       TEXT,
        resolved_at           TEXT,
        timestamp             TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS scheduled_retries (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        payment_id        TEXT NOT NULL,
        original_batch_id TEXT NOT NULL,
        payment_data      TEXT NOT NULL,
        scheduled_for     TEXT NOT NULL,
        status            TEXT NOT NULL DEFAULT 'pending',
        attempt           INTEGER NOT NULL DEFAULT 1,
        result_batch_id   TEXT,
        last_error        TEXT,
        processed_at      TEXT,
        created_at        TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id      TEXT,
        payment_id    TEXT NOT NULL,
        channel       TEXT NOT NULL,
        to_address    TEXT,
        contact_key   TEXT,
        language      TEXT,
        subject       TEXT,
        body          TEXT,
        link_url      TEXT,
        status        TEXT NOT NULL,
        error         TEXT,
        written_by    TEXT,
        note          TEXT,
        created_at    TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS batches (
        batch_id       TEXT PRIMARY KEY,
        execution_mode TEXT,
        source         TEXT,
        total          INTEGER NOT NULL DEFAULT 0,
        started_at     TEXT NOT NULL,
        finished_at    TEXT
    )
    """,
)

INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_audit_payment  ON audit_log(payment_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_audit_batch    ON audit_log(batch_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_audit_time     ON audit_log(timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS ix_rr_batch       ON recovery_results(batch_id, timestamp)",
    "CREATE INDEX IF NOT EXISTS ix_rr_payment     ON recovery_results(payment_id, timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS ix_rr_strategy    ON recovery_results(strategy, timestamp DESC)",
    "CREATE INDEX IF NOT EXISTS ix_rr_class       ON recovery_results(failure_class)",
    "CREATE INDEX IF NOT EXISTS ix_rr_entity      ON recovery_results(razorpay_entity_id)",
    "CREATE INDEX IF NOT EXISTS ix_rr_reference   ON recovery_results(razorpay_reference_id)",
    "CREATE INDEX IF NOT EXISTS ix_rr_settlement  ON recovery_results(settlement_status, simulated)",
    "CREATE INDEX IF NOT EXISTS ix_sched_due      ON scheduled_retries(status, scheduled_for)",
    "CREATE INDEX IF NOT EXISTS ix_sched_payment  ON scheduled_retries(payment_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_batches_time   ON batches(started_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_rr_cohort      ON recovery_results(cohort)",
    "CREATE INDEX IF NOT EXISTS ix_rr_orig_order  ON recovery_results(original_order_id)",
    "CREATE INDEX IF NOT EXISTS ix_msg_contact    ON messages(contact_key, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_msg_batch      ON messages(batch_id, id)",
)

#: Columns added after the first release. Applied idempotently so an existing
#: database upgrades in place rather than needing to be deleted.
_ADDED_COLUMNS = (
    ("recovery_results", "confirmed_amount", "INTEGER NOT NULL DEFAULT 0"),
    ("recovery_results", "settlement_status", "TEXT NOT NULL DEFAULT 'pending'"),
    ("recovery_results", "retry_count", "INTEGER NOT NULL DEFAULT 0"),
    ("recovery_results", "original_amount", "INTEGER NOT NULL DEFAULT 0"),
    ("recovery_results", "razorpay_reference_id", "TEXT"),
    ("recovery_results", "block_rule", "TEXT"),
    ("recovery_results", "simulated", "INTEGER NOT NULL DEFAULT 0"),
    ("recovery_results", "resolved", "INTEGER NOT NULL DEFAULT 0"),
    ("recovery_results", "resolution_note", "TEXT"),
    ("recovery_results", "resolved_at", "TEXT"),
    ("recovery_results", "cohort", "TEXT"),
    ("recovery_results", "original_order_id", "TEXT"),
    ("recovery_results", "fix_category", "TEXT"),
    ("recovery_results", "diagnosed_by", "TEXT"),
    ("recovery_results", "decided_by", "TEXT"),
    ("recovery_results", "error_reason", "TEXT"),
    ("recovery_results", "bank", "TEXT"),
    ("audit_log", "batch_id", "TEXT"),
    ("scheduled_retries", "attempt", "INTEGER NOT NULL DEFAULT 1"),
    ("scheduled_retries", "last_error", "TEXT"),
)


async def init_db() -> None:
    """Open the shared connection and bring the schema up to date."""
    global _conn
    if _conn is not None:
        return

    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)) or ".", exist_ok=True)

    conn = await aiosqlite.connect(DB_PATH)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA synchronous=NORMAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    await conn.execute("PRAGMA busy_timeout=5000")

    for stmt in SCHEMA:
        await conn.execute(stmt)

    for table, column, decl in _ADDED_COLUMNS:
        try:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except aiosqlite.OperationalError:
            pass  # already present

    for stmt in INDEXES:
        await conn.execute(stmt)

    await conn.commit()
    _conn = conn


async def close_db() -> None:
    global _conn
    if _conn is not None:
        with contextlib.suppress(Exception):
            await _conn.close()
        _conn = None


def db() -> aiosqlite.Connection:
    """The shared read connection. Requires `init_db()` to have run."""
    if _conn is None:
        raise RuntimeError("database not initialised — call init_db() first")
    return _conn


@contextlib.asynccontextmanager
async def write() -> AsyncIterator[aiosqlite.Connection]:
    """Serialise an execute/commit pair against other writers.

    Rolls back if the body raises, so a partially-applied write can never be
    committed — important because the audit row and the result row for one
    payment must not diverge.
    """
    conn = db()
    async with _write_lock:
        try:
            yield conn
            await conn.commit()
        except BaseException:
            with contextlib.suppress(Exception):
                await conn.rollback()
            raise


async def fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    cursor = await db().execute(sql, params)
    try:
        return [dict(row) for row in await cursor.fetchall()]
    finally:
        await cursor.close()


async def fetch_one(sql: str, params: tuple = ()) -> Optional[dict]:
    cursor = await db().execute(sql, params)
    try:
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await cursor.close()


async def healthy() -> bool:
    try:
        await fetch_one("SELECT 1 AS ok")
        return True
    except Exception:
        return False
