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
import os
import uuid
from typing import AsyncGenerator, Dict, List, Optional

from audit import log, utc_now
from classifier import classify_payment
from config import EXECUTION_MODE, IS_SIMULATION, LLM_CONCURRENCY
from database import fetch_all, write
from executor import execute_recovery, order_already_paid
from holdout import HOLDOUT, TREATED, assign_cohort, holdout_percent
from messaging import compose, contacted_recently, deliver, email_settings
from models import (
    BatchSummary,
    ClassStats,
    GateResult,
    NON_COLLECTING,
    PaymentRecord,
    RecoveryOutcome,
    StoppingRule,
)
from outreach_rules import MESSAGING_STRATEGIES, check_outreach, contact_key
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
        self.held_out = 0
        self.amount = 0
        self.by_class: Dict[str, ClassStats] = {}
        self.by_strategy: Dict[str, ClassStats] = {}
        self.diagnosed_by: Dict[str, int] = {}
        self.exceptions: List[str] = []
        self.emails_reserved = 0
        self.live_links = 0
        self.slot_lock = asyncio.Lock()
        #: Customers this batch has already decided to message. Workers run
        #: concurrently and the `messages` row is written only after the link
        #: exists, so without this two payments from one customer could both
        #: pass the 24h contact cap and both send an email.
        self.contacted: set = set()

    @property
    def actionable(self) -> int:
        """Payments Aviato acted on (or tried to): treated, not held out."""
        return self.initiated + self.failed

    @property
    def eligible(self) -> int:
        """Payments Aviato acted on: passed every rule and not held out.

        Same definition as GET /batch/{id}, /batch/history and the overview
        (total - skipped - held_out); held-out payments are reported apart.
        """
        return self.actionable

    @property
    def recovery_rate(self) -> float:
        return round(self.initiated / self.actionable * 100, 1) if self.actionable else 0.0

    def bump(self, bucket: Dict[str, ClassStats], key: str, initiated: bool) -> None:
        stats = bucket.setdefault(key, ClassStats())
        stats.total += 1
        if initiated:
            stats.initiated += 1

    async def reserve(self, kind: str, limit: int) -> bool:
        """Take one of a limited number of per-batch slots (emails, live links)."""
        async with self.slot_lock:
            used = self.emails_reserved if kind == "email" else self.live_links
            if used >= limit:
                return False
            if kind == "email":
                self.emails_reserved += 1
            else:
                self.live_links += 1
            return True


def _live_link_limit() -> int:
    """Razorpay test mode allows only 30 payment links per account."""
    try:
        return max(0, int(os.getenv("AVIATO_LIVE_LINK_MAX_PER_BATCH", "10")))
    except ValueError:
        return 10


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
    cohort: Optional[str] = None,
    fix_category: Optional[str] = None,
    diagnosed_by: Optional[str] = None,
    decided_by: Optional[str] = None,
    settlement_status: Optional[str] = None,
) -> None:
    """Single place any recovery_results row is written."""
    status = settlement_status or ("pending" if initiated else "n/a")
    async with write() as conn:
        await conn.execute(
            """INSERT INTO recovery_results
                   (batch_id, payment_id, failure_class, strategy, recovered,
                    confirmed, settlement_status, amount, original_amount,
                    confirmed_amount, method,
                    retry_count, razorpay_entity_id, razorpay_reference_id,
                    block_reason, block_rule, simulated, resolved, timestamp,
                    cohort, original_order_id, fix_category, diagnosed_by,
                    decided_by, error_reason, bank)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, 0, ?,
                       ?, ?, ?, ?, ?, ?, ?)""",
            (
                batch_id,
                payment.id,
                failure_class,
                strategy,
                1 if initiated else 0,
                status,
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
                cohort,
                payment.order_id,
                fix_category,
                diagnosed_by,
                decided_by,
                payment.error_reason,
                payment.bank,
            ),
        )


async def _block(
    *,
    payment: PaymentRecord,
    index: int,
    batch_id: str,
    counters: _Counters,
    emit,
    gate: GateResult,
    stage: str,
) -> None:
    """Record and announce a payment stopped by a rule, deferring it if the
    rule only says "not yet"."""
    scheduled = False
    if gate.retry_after_minutes and gate.rule in _DEFERRABLE:
        scheduled = await schedule_cooldown_retry(
            payment, batch_id, gate.retry_after_minutes, reason=gate.reason
        )

    # The gate already logged its own verdict; a pre-action block has not.
    if stage == "outreach":
        await log(
            payment.id,
            "outreach_check",
            batch_id=batch_id,
            decision="blocked",
            details={
                "rule": gate.rule.value,
                "reason": gate.reason,
                "retry_after_minutes": gate.retry_after_minutes,
                "scheduled": scheduled,
            },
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


#: Rules that mean "not yet" rather than "never": the payment is queued.
_DEFERRABLE = frozenset(
    {
        StoppingRule.COOLDOWN,
        StoppingRule.QUIET_HOURS,
        StoppingRule.NPCI_PEAK_HOURS,
        StoppingRule.CONTACT_CAP,
    }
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
        # ── 1. Compliance gate: before any model call or payment call ──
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
            await _block(
                payment=payment, index=index, batch_id=batch_id,
                counters=counters, emit=emit, gate=gate, stage="gate",
            )
            return

        # ── 2. Holdout assignment: stable per payment id ───────────────
        cohort = assign_cohort(payment.id)

        # ── 3. Diagnose: Razorpay reason table first, Claude if unclear ─
        classification = await classify_payment(payment)
        counters.diagnosed_by[classification.diagnosed_by] = (
            counters.diagnosed_by.get(classification.diagnosed_by, 0) + 1
        )
        await log(
            payment.id,
            "classify_done",
            batch_id=batch_id,
            decision=classification.failure_class.value,
            outcome=classification.diagnosed_by,
            details={
                "fix_category": classification.fix_category.value,
                "diagnosed_by": classification.diagnosed_by,
                "error_reason": payment.error_reason,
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
                "fix_category": classification.fix_category.value,
                "diagnosed_by": classification.diagnosed_by,
                "confidence": classification.confidence,
                "reasoning": classification.reasoning,
                "cohort": cohort,
            }
        )

        # ── 4. Choose the intervention ─────────────────────────────────
        decision = await select_strategy(classification, payment)
        await log(
            payment.id,
            "strategy_selected",
            batch_id=batch_id,
            decision=decision.strategy.value,
            outcome=decision.decided_by,
            details={
                "reasoning": decision.reasoning,
                "decided_by": decision.decided_by,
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
                "decided_by": decision.decided_by,
                "reasoning": decision.reasoning,
            }
        )

        collecting = decision.strategy not in NON_COLLECTING

        # ── 5. Pre-action checks: already paid? allowed right now? ──────
        if collecting:
            paid = await order_already_paid(payment.order_id)
            if paid:
                await _block(
                    payment=payment, index=index, batch_id=batch_id,
                    counters=counters, emit=emit, stage="outreach",
                    gate=GateResult(
                        proceed=False,
                        rule=StoppingRule.ALREADY_PAID,
                        reason=(
                            f"Live check: order {payment.order_id} already has a "
                            f"captured payment; not asking the customer to pay twice"
                        ),
                    ),
                )
                return

            key = contact_key(payment)
            seen_before = await contacted_recently(key)
            # No await between this check and the claim below, so it is
            # atomic on the event loop.
            timing = check_outreach(
                decision.strategy,
                payment,
                contacted_recently=seen_before or (key is not None and key in counters.contacted),
            )
            if (
                timing.proceed
                and key is not None
                and cohort != HOLDOUT
                and decision.strategy in MESSAGING_STRATEGIES
            ):
                counters.contacted.add(key)
            if not timing.proceed:
                await _block(
                    payment=payment, index=index, batch_id=batch_id,
                    counters=counters, emit=emit, gate=timing, stage="outreach",
                )
                return

        # ── 6. Held out: same checks as treated, but never contacted ───
        # The split happens only here, after the already-paid and timing
        # checks, so both groups are filtered the same way and the lift
        # comparison is like-for-like. Only payments Aviato would chase
        # (a collecting action) enter the experiment.
        if collecting and cohort == HOLDOUT:
            await log(
                payment.id,
                "held_out",
                batch_id=batch_id,
                decision="holdout",
                outcome="no_action",
                details={
                    "holdout_percent": holdout_percent(),
                    "would_have_sent": decision.strategy.value,
                    "note": (
                        "Control group: no message is sent, so we can measure "
                        "how many customers pay again on their own."
                    ),
                },
            )
            await _record_result(
                batch_id=batch_id,
                payment=payment,
                failure_class=classification.failure_class.value,
                strategy="holdout",
                initiated=False,
                amount=0,
                entity_id=None,
                reference_id=None,
                block_reason=None,
                block_rule=None,
                simulated=IS_SIMULATION,
                cohort=HOLDOUT,
                fix_category=classification.fix_category.value,
                diagnosed_by=classification.diagnosed_by,
                decided_by=decision.decided_by,
                settlement_status="pending",
            )
            counters.held_out += 1
            counters.bump(counters.by_class, classification.failure_class.value, False)
            counters.bump(counters.by_strategy, "holdout", False)
            await emit(
                {
                    "type": "held_out",
                    "index": index,
                    "payment_id": payment.id,
                    "failure_class": classification.failure_class.value,
                    "fix_category": classification.fix_category.value,
                }
            )
            return

        # ── 7. Execute: logged before it runs, per the audit contract ──
        await log(
            payment.id,
            "execute_start",
            batch_id=batch_id,
            decision=decision.strategy.value,
            details={"execution_mode": EXECUTION_MODE},
        )
        if collecting and not IS_SIMULATION and not await counters.reserve(
            "live_link", _live_link_limit()
        ):
            outcome = RecoveryOutcome(
                payment_id=payment.id,
                strategy=decision.strategy,
                success=False,
                amount=0,
                details=(
                    f"Live payment-link limit for one batch ({_live_link_limit()}) "
                    f"reached; Razorpay test mode allows only 30 links per account"
                ),
            )
        else:
            outcome = await execute_recovery(decision, payment)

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
            cohort=TREATED if collecting else None,
            fix_category=classification.fix_category.value,
            diagnosed_by=classification.diagnosed_by,
            decided_by=decision.decided_by,
        )

        # ── 8. Tell the customer: the email carries the link ───────────
        message = None
        if initiated and decision.strategy in MESSAGING_STRATEGIES:
            # The link exists and its row is written, so a failure from here
            # on must not turn the payment into "failed" in the summary; it
            # is logged as a message failure instead.
            try:
                copy = await compose(payment, classification, decision.strategy)
                allow = await counters.reserve("email", email_settings()["max_per_batch"])
                message = await deliver(
                    batch_id=batch_id,
                    payment=payment,
                    copy=copy,
                    link_url=outcome.short_url,
                    contact_key=contact_key(payment),
                    allow_send=allow,
                )
            except Exception as exc:  # noqa: BLE001 - never lose a counted link
                message = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
            await log(
                payment.id,
                "message",
                batch_id=batch_id,
                decision="email",
                outcome=message["status"],
                details=message,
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
                "message": message,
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
        f"{counters.held_out} held out, {counters.skipped} blocked, "
        f"₹{counters.amount / 100:,.0f} in recovery"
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
        "held_out": counters.held_out,
        "diagnosed_by": dict(counters.diagnosed_by),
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
             FROM recovery_results
            WHERE batch_id = ? AND COALESCE(cohort, '') != 'holdout'""",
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
            stats.confirmed += (row["confirmed"] or 0) if row["recovered"] else 0

    return BatchSummary(
        batch_id=final.get("batch_id", ""),
        execution_mode=final.get("execution_mode", EXECUTION_MODE),
        total=final.get("total", len(payments)),
        eligible=final.get("eligible", 0),
        initiated=final.get("initiated", 0),
        confirmed=final.get("confirmed", 0),
        failed=final.get("failed", 0),
        skipped=final.get("skipped", 0),
        held_out=final.get("held_out", 0),
        diagnosed_by=final.get("diagnosed_by", {}),
        total_amount_initiated=final.get("total_amount_initiated", 0),
        recovery_rate=final.get("recovery_rate", 0.0),
        by_failure_class=by_class,
        by_strategy=by_strategy,
        exceptions=exceptions,
        started_at=final.get("started_at", utc_now()),
        finished_at=final.get("finished_at", utc_now()),
    )
