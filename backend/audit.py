"""The audit trail.

Track 03's bar is an auditable agent, so every decision is written *before*
the action it authorises is executed. `log()` is therefore called on the way
in to each pipeline stage, not on the way out.

Rows are append-only. Nothing in the codebase updates or deletes an audit
row; the merchant-resolution flow records its own `escalation_resolved` entry
rather than mutating history.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from typing import Optional

from database import fetch_all, write


def utc_now() -> str:
    """Timezone-aware UTC timestamp — the only clock this app reads."""
    return datetime.now(timezone.utc).isoformat()


async def log(
    payment_id: str,
    action: str,
    *,
    batch_id: Optional[str] = None,
    decision: Optional[str] = None,
    outcome: Optional[str] = None,
    details: Optional[dict] = None,
) -> None:
    """Append one immutable step to the trail.

    Audit logging must never take the pipeline down: a failure here is
    reported to stderr and swallowed, because losing one trail row is
    strictly better than aborting a recovery batch mid-flight.
    """
    try:
        async with write() as conn:
            await conn.execute(
                """INSERT INTO audit_log
                       (payment_id, batch_id, action, decision, outcome, details, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    payment_id,
                    batch_id,
                    action,
                    decision,
                    outcome,
                    json.dumps(details, default=str) if details else None,
                    utc_now(),
                ),
            )
    except Exception as exc:  # pragma: no cover - defensive
        print(f"[audit] failed to record {action} for {payment_id}: {exc}")


async def get_audit_trail(
    payment_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    limit: int = 200,
) -> list[dict]:
    """Trail for one payment (chronological) or the most recent overall."""
    limit = max(1, min(limit, 2000))

    if payment_id:
        return await fetch_all(
            "SELECT * FROM audit_log WHERE payment_id = ? ORDER BY id ASC LIMIT ?",
            (payment_id, limit),
        )
    if batch_id:
        return await fetch_all(
            "SELECT * FROM audit_log WHERE batch_id = ? ORDER BY id ASC LIMIT ?",
            (batch_id, limit),
        )
    return await fetch_all(
        "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
    )


_EXPORT_COLUMNS = (
    "timestamp",
    "batch_id",
    "payment_id",
    "action",
    "decision",
    "outcome",
    "reason",
    "confidence",
    "amount_paise",
    "razorpay_entity_id",
    "simulated",
    "details_json",
)


async def export_csv(batch_id: Optional[str] = None, payment_id: Optional[str] = None) -> str:
    """Flatten the trail to CSV for a compliance reviewer.

    The nested `details` blob is unpacked into named columns so the file is
    readable in a spreadsheet, with the raw JSON preserved in the last column
    so nothing is lost.
    """
    if payment_id:
        rows = await fetch_all(
            "SELECT * FROM audit_log WHERE payment_id = ? ORDER BY id ASC", (payment_id,)
        )
    elif batch_id:
        rows = await fetch_all(
            "SELECT * FROM audit_log WHERE batch_id = ? ORDER BY id ASC", (batch_id,)
        )
    else:
        rows = await fetch_all("SELECT * FROM audit_log ORDER BY id DESC LIMIT 5000")

    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_EXPORT_COLUMNS, extrasaction="ignore")
    writer.writeheader()

    for row in rows:
        details = {}
        if row.get("details"):
            try:
                parsed = json.loads(row["details"])
                if isinstance(parsed, dict):
                    details = parsed
            except (ValueError, TypeError):
                details = {}

        writer.writerow(
            {
                "timestamp": row.get("timestamp"),
                "batch_id": row.get("batch_id") or details.get("batch_id") or "",
                "payment_id": row.get("payment_id"),
                "action": row.get("action"),
                "decision": row.get("decision") or "",
                "outcome": row.get("outcome") or "",
                "reason": details.get("reason") or details.get("reasoning") or "",
                "confidence": details.get("confidence", ""),
                "amount_paise": details.get("amount", ""),
                "razorpay_entity_id": details.get("razorpay_entity_id") or "",
                "simulated": details.get("simulated", ""),
                "details_json": row.get("details") or "",
            }
        )

    return buf.getvalue()
