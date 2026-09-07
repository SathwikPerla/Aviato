"""The agent loop: detect → diagnose → intervene → audit.

There is **one** implementation of the loop. `run_batch_streaming()` is the
generator that does the work and emits progress events; `run_batch()` simply
drains it and returns the final summary. The previous version maintained two
near-identical copies which had already diverged (only one of them recorded
`by_strategy`, and the duplicated INSERT statements had drifted apart) — a
single source removes that whole class of bug.

Concurrency and event ordering
------------------------------
Payments are processed by a bounded worker pool (`AVIATO_LLM_CONCURRENCY`).
Each worker pushes its payment's events onto a shared queue *in order*, so
the per-payment sequence the dashboard depends on — `processing → classified
→ strategy → result` — is always intact. Different payments interleave, which
is why every event carries `completed` and `total`: the progress bar counts
completions and therefore only ever moves forward.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import AsyncGenerator, Dict, List, Optional

from audit import log, utc_now
from classifier import classify_payment
from config import EXECUTION_MODE, LLM_CONCURRENCY
from database import fetch_all, write
from executor import execute_recovery
from models import (
    BatchSummary,
    ClassStats,
    NON_COLLECTING,
    PaymentRecord,
    StoppingRule,
)
from retry_scheduler import schedule_cooldown_retry
from stopping_rules import check_stopping_rules
from strategy import select_strategy

#: Sentinel pushed onto the queue when a worker finishes a payment.
_DONE = object()


class _Counters:
    """Mutable batch tallies, updated under the event lock."""

    def __init__(self, total: int):
        self.total = total
        self.completed = 0
        self.initiated = 0
        self.confirmed = 0
        self.failed = 0
        self.skipped = 0
        self.amount = 0
        self.by_class: Dict[str, ClassStats] = {}
        self.by_strategy: Dict[str, ClassStats] = {}
        self.exceptions: List[str] = []

    @property
    def eligible(self) -> int:
        return self.initiated + self.failed

    @property
    def recovery_rate(self) -> float:
        return round(self.initiated / self.eligible * 100, 1) if self.eligible else 0.0

    def bump(self, bucket: Dict[str, ClassStats], key: str, initiated: bool) -> None:
        stats = bucket.setdefault(key, ClassStats())
        stats.total += 1
        if initiated:
            stats.initiated += 1


async def _record_result(
    *,
    batch_id: str,
    payment: PaymentRecord,
    failure_class: str,
    strategy: str,
    initiated: bool,
    amount: int,
    entity_id: Optional[str],
    reference_id: Optional[str],
    block_reason: Optional[str],
    block_rule: Optional[str],
    simulated: bool,
) -> None:
    """Single place any recovery_results row is written."""
    async with write() as conn:
        await conn.execute(
            """INSERT INTO recovery_results
                   (batch_id, payment_id, failure_class, strategy, recovered,
                    confirmed, settlement_status, amount, original_amount,
                    confirmed_amount, method,
                    retry_count, razorpay_entity_id, razorpay_reference_id,
                    block_reason, block_rule, simulated, resolved, timestamp)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                batch_id,
                payment.id,
                failure_class,
                strategy,
                1 if initiated else 0,
                "pending" if initiated else "n/a",
                amount,
                payment.amount,
                payment.method,
                payment.retry_count,
                entity_id,
                reference_id,
                block_reason,
                block_rule,
                1 if simulated else 0,
                utc_now(),
            ),
        )


async def _process_one(
    payment: PaymentRecord,
    index: int,
    batch_id: str,
    counters: _Counters,
    emit,
) -> None:
    """Run the full loop for one payment, emitting its events in order."""
    total = counters.total

    await emit(
        {
            "type": "processing",
            "index": index,
            "total": total,
            "payment_id": payment.id,
            "method": payment.method,
            "amount": payment.amount,
        }
    )

    try:
        # ── 1. Compliance gate — before any model call or payment call ──
        gate = check_stopping_rules(payment)
        await log(
            payment.id,
            "gate_check",
            batch_id=batch_id,
            decision="proceed" if gate.proceed else "blocked",
            details={
                "rule": gate.rule.value,
                "reason": gate.reason,
                "retry_after_minutes": gate.retry_after_minutes,
            },
        )

        if not gate.proceed:
            scheduled = False
            if gate.rule is StoppingRule.COOLDOWN and gate.retry_after_minutes:
                scheduled = await schedule_cooldown_retry(
                    payment, batch_id, gate.retry_after_minutes
                )

            await _record_result(
                batch_id=batch_id,
                payment=payment,
                failure_class="blocked_by_rule",
                strategy="blocked",
                initiated=False,
                amount=0,
                entity_id=None,
                reference_id=None,
                block_reason=gate.reason,
                block_rule=gate.rule.value,
                simulated=False,
            )

            counters.skipped += 1
            counters.bump(counters.by_class, "blocked_by_rule", False)
            counters.bump(counters.by_strategy, "blocked", False)

            await emit(
                {
                    "type": "blocked",
                    "index": index,
                    "payment_id": payment.id,
                    "rule": gate.rule.value,
                    "reason": gate.reason,
                    "scheduled": scheduled,
                    "retry_in_minutes": gate.retry_after_minutes,
                }
            )
            return

        # ── 2. Diagnose ────────────────────────────────────────────────
        classification = await classify_payment(payment)
        await log(
            payment.id,
            "classify_done",
            batch_id=batch_id,
            decision=classification.failure_class.value,
            outcome="fallback" if classification.fallback else "model",
            details={
                "confidence": classification.confidence,
                "reasoning": classification.reasoning,
                "fallback": classification.fallback,
            },
        )
        await emit(
            {
                "type": "classified",
                "index": index,
                "payment_id": payment.id,
                "failure_class": classification.failure_class.value,
                "confidence": classification.confidence,
                "reasoning": classification.reasoning,
            }
        )

        # ── 3. Choose the intervention ─────────────────────────────────
        decision = await select_strategy(classification, payment)
        await log(
            payment.id,
            "strategy_selected",
            batch_id=batch_id,
            decision=decision.strategy.value,
            outcome="fallback" if decision.fallback else "model",
            details={
                "reasoning": decision.reasoning,
                "coerced_from": decision.coerced_from,
                "fallback": decision.fallback,
            },
        )
        await emit(
            {
                "type": "strategy",
                "index": index,
                "payment_id": payment.id,
                "strategy": decision.strategy.value,
                "reasoning": decision.reasoning,
            }
        )

        # ── 4. Execute — logged before it runs, per the audit contract ──
        await log(
            payment.id,
            "execute_start",
            batch_id=batch_id,
            decision=decision.strategy.value,
            details={"execution_mode": EXECUTION_MODE},
        )
        outcome = await execute_recovery(decision, payment)

        collecting = decision.strategy not in NON_COLLECTING
        initiated = outcome.success and collecting

        await log(
            payment.id,
            "execute_done",
            batch_id=batch_id,
            decision=decision.strategy.value,
            outcome="initiated" if initiated else ("handed_off" if outcome.success else "failed"),
            details={
                "details": outcome.details,
                "amount": outcome.amount if initiated else 0,
                "razorpay_entity_id": outcome.razorpay_entity_id,
                "short_url": outcome.short_url,
                "simulated": outcome.simulated,
            },
        )

        await _record_result(
            batch_id=batch_id,
            payment=payment,
            failure_class=classification.failure_class.value,
            strategy=decision.strategy.value,
            initiated=initiated,
            amount=outcome.amount if initiated else 0,
            entity_id=outcome.razorpay_entity_id,
            reference_id=outcome.razorpay_reference_id,
            block_reason=None if outcome.success else outcome.details,
            block_rule=None,
            simulated=outcome.simulated,
        )

        if initiated:
            counters.initiated += 1
            counters.amount += outcome.amount
        else:
            counters.failed += 1
        counters.bump(counters.by_class, classification.failure_class.value, initiated)
        counters.bump(counters.by_strategy, decision.strategy.value, initiated)

        await emit(
            {
                "type": "result",
                "index": index,
                "payment_id": payment.id,
                "success": outcome.success,
                "initiated": initiated,
                "details": outcome.details,
                "amount": outcome.amount if initiated else 0,
                "razorpay_entity_id": outcome.razorpay_entity_id,
                "short_url": outcome.short_url,
                "simulated": outcome.simulated,
            }
        )

    except Exception as exc:  # pragma: no cover - safety net per payment
        counters.failed += 1
        counters.exceptions.append(f"{payment.id}: {exc}")
        await log(
            payment.id,
            "error",
            batch_id=batch_id,
            outcome="error",
            details={"error": f"{type(exc).__name__}: {exc}"},
        )
        await emit(
            {
                "type": "error",
                "index": index,
                "payment_id": payment.id,
                "error": f"{type(exc).__name__}: {exc}"[:200],
            }
        )


async def run_batch_streaming(
    payments: List[PaymentRecord],
    *,
    source: str = "synthetic",
) -> AsyncGenerator[dict, None]:
    """Run a batch, yielding progress events as they happen."""
    batch_id = f"batch_{uuid.uuid4().hex[:10]}"
    started_at = utc_now()
    counters = _Counters(len(payments))

    async with write() as conn:
        await conn.execute(
            """INSERT OR REPLACE INTO batches
                   (batch_id, execution_mode, source, total, started_at)
               VALUES (?, ?, ?, ?, ?)""",
            (batch_id, EXECUTION_MODE, source, counters.total, started_at),
        )

    queue: asyncio.Queue = asyncio.Queue()
    lock = asyncio.Lock()

    async def emit(event: dict) -> None:
        """Stamp progress onto an event and queue it."""
        async with lock:
            event["completed"] = counters.completed
            event["total"] = counters.total
            await queue.put(event)

    yield {
        "type": "start",
        "batch_id": batch_id,
        "total": counters.total,
        "execution_mode": EXECUTION_MODE,
        "completed": 0,
    }

    semaphore = asyncio.Semaphore(max(1, LLM_CONCURRENCY))

    async def worker(payment: PaymentRecord, index: int) -> None:
        async with semaphore:
            try:
                await _process_one(payment, index, batch_id, counters, emit)
            finally:
                async with lock:
                    counters.completed += 1
                await queue.put(_DONE)

    tasks = [
        asyncio.create_task(worker(payment, i))
        for i, payment in enumerate(payments, 1)
    ]

    try:
        remaining = len(tasks)
        while remaining:
            item = await queue.get()
            if item is _DONE:
                remaining -= 1
                continue
            yield item

        # Drain anything queued between the last event and the last sentinel.
        while not queue.empty():
            item = queue.get_nowait()
            if item is not _DONE:
                yield item

    except (asyncio.CancelledError, GeneratorExit):
        # The client hung up (closed the SSE stream). Stop the workers rather
        # than leaving them to finish a batch nobody is watching.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    await asyncio.gather(*tasks, return_exceptions=True)

    finished_at = utc_now()
    async with write() as conn:
        await conn.execute(
            "UPDATE batches SET finished_at = ? WHERE batch_id = ?",
            (finished_at, batch_id),
        )

    print(
        f"[aviato] batch {batch_id} ({EXECUTION_MODE}) — "
        f"{counters.initiated}/{counters.total} initiated, "
        f"{counters.skipped} blocked, ₹{counters.amount / 100:,.0f} in recovery"
    )

    yield {
        "type": "done",
        "batch_id": batch_id,
        "execution_mode": EXECUTION_MODE,
        "total": counters.total,
        "completed": counters.completed,
        "eligible": counters.eligible,
        "initiated": counters.initiated,
        "confirmed": 0,  # confirmations arrive later, via reconcile
        "failed": counters.failed,
        "skipped": counters.skipped,
        "total_amount_initiated": counters.amount,
        "recovery_rate": counters.recovery_rate,
        "started_at": started_at,
        "finished_at": finished_at,
    }


async def run_batch(
    payments: List[PaymentRecord], *, source: str = "synthetic"
) -> BatchSummary:
    """Run a batch to completion and return the summary.

    Drains `run_batch_streaming` so there is exactly one implementation of
    the loop.
    """
    final: dict = {}
    by_class: Dict[str, ClassStats] = {}
    by_strategy: Dict[str, ClassStats] = {}
    exceptions: List[str] = []

    async for event in run_batch_streaming(payments, source=source):
        if event["type"] == "done":
            final = event
        elif event["type"] == "error":
            exceptions.append(f"{event['payment_id']}: {event['error']}")
        elif event["type"] == "result":
            pass  # tallies are recomputed below from the final event

    # Re-derive the per-class / per-strategy split from the stored rows so the
    # summary and GET /batch/{id} can never disagree.
    rows = await fetch_all(
        """SELECT failure_class, strategy, recovered, confirmed
             FROM recovery_results WHERE batch_id = ?""",
        (final.get("batch_id", ""),),
    )
    for row in rows:
        for bucket, key in (
            (by_class, row["failure_class"]),
            (by_strategy, row["strategy"]),
        ):
            stats = bucket.setdefault(key or "unknown", ClassStats())
            stats.total += 1
            stats.initiated += row["recovered"] or 0
            stats.confirmed += row["confirmed"] or 0

    return BatchSummary(
        batch_id=final.get("batch_id", ""),
        execution_mode=final.get("execution_mode", EXECUTION_MODE),
        total=final.get("total", len(payments)),
        eligible=final.get("eligible", 0),
        initiated=final.get("initiated", 0),
        confirmed=final.get("confirmed", 0),
        failed=final.get("failed", 0),
        skipped=final.get("skipped", 0),
        total_amount_initiated=final.get("total_amount_initiated", 0),
        recovery_rate=final.get("recovery_rate", 0.0),
        by_failure_class=by_class,
        by_strategy=by_strategy,
        exceptions=exceptions,
        started_at=final.get("started_at", utc_now()),
        finished_at=final.get("finished_at", utc_now()),
    )
