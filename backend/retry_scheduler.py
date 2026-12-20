"""Deferred retries — the other half of the cooldown rule.

A payment deferred by a timing rule (cooldown, quiet hours, NPCI AutoPay
hours, the 24h contact cap) is not dropped; it is queued and re-run once the
window ends, and queued again if the re-run is deferred once more. That is what makes the cooldown a *stopping
rule* rather than a silent discard: the agent still recovers the money, just
not before it is allowed to.

The same loop also settles simulated recoveries (see `reconcile`), so in
simulation mode the confirmed figures move on the same cadence a real
webhook would drive them.

Two fixes over the original implementation:

* **De-duplication.** Re-running a batch used to enqueue a second pending
  retry for the same payment every time. `schedule_cooldown_retry` now
  returns False if that payment already has one pending.
* **Bounded attempts.** A retry that keeps failing is retried a few times
  with backoff and then parked as `exhausted`, instead of being marked
  `failed` and forgotten on the first error.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from audit import log, utc_now
from config import SCHEDULER_POLL_SECONDS, IS_SIMULATION
from database import fetch_all, fetch_one, write
from models import PaymentRecord

#: How many times a queued retry may be attempted before being parked.
MAX_SCHEDULE_ATTEMPTS = 3

#: Never process more than this many due retries in one tick.
BATCH_LIMIT = 10


async def schedule_cooldown_retry(
    payment: PaymentRecord,
    batch_id: str,
    remaining_minutes: int,
    reason: str = "cooldown window had not elapsed",
) -> bool:
    """Queue a payment to be retried once its cooldown expires.

    Returns True if a new row was queued, False if one was already pending.

    Only a *pending* row counts as a duplicate. A `processing` row is the
    re-run happening right now; if that re-run is deferred again (NPCI hours
    ending inside quiet hours, say) it must queue a fresh row, or the payment
    is dropped when the processing row is marked completed.
    """
    existing = await fetch_one(
        """SELECT id FROM scheduled_retries
            WHERE payment_id = ? AND status = 'pending'
            LIMIT 1""",
        (payment.id,),
    )
    if existing:
        return False

    # One extra minute of headroom so the retry cannot land a few seconds
    # early and be blocked by the very rule that queued it.
    scheduled_for = (
        datetime.now(timezone.utc) + timedelta(minutes=remaining_minutes + 1)
    ).isoformat()

    async with write() as conn:
        await conn.execute(
            """INSERT INTO scheduled_retries
                   (payment_id, original_batch_id, payment_data, scheduled_for,
                    status, attempt, created_at)
               VALUES (?, ?, ?, ?, 'pending', 1, ?)""",
            (
                payment.id,
                batch_id,
                payment.model_dump_json(),
                scheduled_for,
                utc_now(),
            ),
        )

    await log(
        payment.id,
        "retry_scheduled",
        batch_id=batch_id,
        decision="deferred",
        details={
            "scheduled_for": scheduled_for,
            "wait_minutes": remaining_minutes + 1,
            "reason": reason,
        },
    )
    return True


async def _claim(row_id: int) -> bool:
    """Atomically move a pending row to `processing`. False if lost the race."""
    async with write() as conn:
        cursor = await conn.execute(
            """UPDATE scheduled_retries
                  SET status = 'processing'
                WHERE id = ? AND status = 'pending'""",
            (row_id,),
        )
        return cursor.rowcount > 0


async def process_due_retries() -> int:
    """Run every retry whose cooldown has expired. Returns how many ran."""
    # Imported late: batch_runner imports this module for scheduling.
    from batch_runner import run_batch_streaming

    now = datetime.now(timezone.utc).isoformat()
    due = await fetch_all(
        """SELECT id, payment_id, payment_data, attempt
             FROM scheduled_retries
            WHERE status = 'pending' AND scheduled_for <= ?
            ORDER BY scheduled_for ASC
            LIMIT ?""",
        (now, BATCH_LIMIT),
    )
    if not due:
        return 0

    processed = 0
    for row in due:
        if not await _claim(row["id"]):
            continue

        try:
            # Re-run the payment exactly as it was deferred. A deferral is not
            # an attempt, so retry_count / last_retry_at are NOT bumped here:
            # stamping last_retry_at=now made the cooldown rule block every
            # re-run on the spot, and the row was then marked completed, so a
            # deferred payment was silently dropped. Real attempts are counted
            # from Aviato's own initiated rows (razorpay_ingest).
            payment = PaymentRecord(**json.loads(row["payment_data"]))
            # The snapshot may be stale: the payment could have been acted on
            # in another batch since. Refresh its attempt history from
            # Aviato's own rows so the cooldown and attempt cap see the truth.
            from razorpay_ingest import with_retry_history

            fresh = await with_retry_history([payment])
            if fresh:
                payment = fresh[0]

            result_batch_id = None
            async for event in run_batch_streaming([payment], source="scheduled_retry"):
                if event["type"] == "done":
                    result_batch_id = event["batch_id"]

            async with write() as conn:
                await conn.execute(
                    """UPDATE scheduled_retries
                          SET status = 'completed',
                              result_batch_id = ?,
                              processed_at = ?
                        WHERE id = ?""",
                    (result_batch_id, utc_now(), row["id"]),
                )

            await log(
                row["payment_id"],
                "retry_executed",
                batch_id=result_batch_id,
                decision="cooldown_elapsed",
                outcome="completed",
                details={"attempt": row["attempt"]},
            )
            processed += 1
            print(f"[scheduler] retried {row['payment_id']} -> {result_batch_id}")

        except Exception as exc:
            attempt = (row["attempt"] or 1) + 1
            exhausted = attempt > MAX_SCHEDULE_ATTEMPTS

            if exhausted:
                next_status, scheduled_for = "exhausted", None
            else:
                next_status = "pending"
                scheduled_for = (
                    datetime.now(timezone.utc) + timedelta(minutes=5 * attempt)
                ).isoformat()

            async with write() as conn:
                if scheduled_for:
                    await conn.execute(
                        """UPDATE scheduled_retries
                              SET status = ?, attempt = ?, last_error = ?,
                                  scheduled_for = ?
                            WHERE id = ?""",
                        (next_status, attempt, str(exc)[:300], scheduled_for, row["id"]),
                    )
                else:
                    await conn.execute(
                        """UPDATE scheduled_retries
                              SET status = ?, attempt = ?, last_error = ?,
                                  processed_at = ?
                            WHERE id = ?""",
                        (next_status, attempt, str(exc)[:300], utc_now(), row["id"]),
                    )

            await log(
                row["payment_id"],
                "retry_failed",
                outcome="exhausted" if exhausted else "will_retry",
                details={"error": str(exc)[:300], "attempt": attempt},
            )
            print(f"[scheduler] retry for {row['payment_id']} failed: {exc}")

    return processed


async def scheduler_loop() -> None:
    """Background task: drive deferred retries and simulated settlement."""
    from reconcile import settle_simulated

    print(
        f"[scheduler] started — polling every {SCHEDULER_POLL_SECONDS}s"
        + (" (simulated settlement on)" if IS_SIMULATION else "")
    )
    while True:
        try:
            retried = await process_due_retries()
            if retried:
                print(f"[scheduler] processed {retried} deferred retries")

            if IS_SIMULATION:
                settled = await settle_simulated()
                if settled:
                    print(f"[scheduler] settled {settled} simulated recoveries")

        except asyncio.CancelledError:
            print("[scheduler] stopped")
            raise
        except Exception as exc:  # pragma: no cover - keep the loop alive
            print(f"[scheduler] loop error: {exc}")

        await asyncio.sleep(SCHEDULER_POLL_SECONDS)
