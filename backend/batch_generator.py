"""Synthetic failed-payment batches for demos, tests and load runs.

The distributions here are the point: a batch that is 100% cleanly-recoverable
payments proves nothing. This generator deliberately produces a realistic mix
in which roughly a fifth of every batch is *blocked by a compliance rule* —
exhausted attempts, an active cooldown, a sub-₹10 amount, or a payment past
the 72-hour window — so every run exercises the stopping rules and the
deferred-retry queue rather than just the happy path.

All timestamps are timezone-aware UTC, matching what the frontend sends via
`Date.toISOString()`, so the compliance gate sees one consistent shape.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from config import STOPPING_RULES
from models import PaymentRecord

#: (method, error_code, error_description, status) — the failure surface the
#: classifier has to cover, spanning all six real failure classes.
FAILURE_SCENARIOS: Tuple[dict, ...] = (
    {
        "method": "upi",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "Payment failed due to UPI timeout",
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": "GATEWAY_ERROR",
        "error_description": "UPI app not responding, transaction not confirmed",
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "Invalid VPA — payee address could not be resolved",
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "Card declined by issuing bank",
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "Insufficient funds on the card",
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": "GATEWAY_ERROR",
        "error_description": "Bank server timeout, transaction not processed",
        "status": "failed",
    },
    {
        "method": "netbanking",
        "error_code": "GATEWAY_ERROR",
        "error_description": "Bank gateway timed out",
        "status": "failed",
    },
    {
        "method": "netbanking",
        "error_code": "GATEWAY_ERROR",
        "error_description": "Bank portal unavailable during peak hours",
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": None,
        "error_description": "Customer dropped off at the payment screen",
        "status": "created",
    },
    {
        "method": "card",
        "error_code": None,
        "error_description": "Checkout opened, card details never submitted",
        "status": "created",
    },
    {
        "method": "emandate",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "eMandate registration failed due to bank rejection",
        "status": "failed",
    },
    {
        "method": "nach",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "NACH debit failed: insufficient funds",
        "status": "failed",
    },
    {
        "method": "subscription",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "Subscription renewal failed — card authentication expired",
        "status": "failed",
    },
    {
        "method": "recurring",
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "Recurring payment failed — UPI mandate limit exceeded",
        "status": "failed",
    },
)

#: Realistic Indian D2C ticket sizes, in paise. Long tail on purpose so the
#: strategy engine's amount tiers actually get exercised.
AMOUNTS: Tuple[int, ...] = (
    19_900, 29_900, 49_900, 59_900, 79_900, 99_900,
    119_900, 149_900, 199_900, 249_900, 299_900,
    499_900, 749_900, 999_900, 1_499_900,
)

#: Amounts below the ₹10 recovery floor — these must be blocked, not chased.
DUST_AMOUNTS: Tuple[int, ...] = (100, 250, 400, 700, 900)


def _retry_state(
    rng: random.Random, now: datetime
) -> Tuple[int, Optional[str], str]:
    """Pick a retry history. Returns (retry_count, last_retry_at, label).

    Mirrors what a real processor's recovery queue looks like:
      55%  first-time failure, nothing attempted yet
      22%  retried once, cooldown has elapsed -> eligible
      10%  retried once, still inside cooldown -> blocked, then queued
       8%  attempts exhausted -> blocked, escalated
       5%  retried twice, eligible
    """
    roll = rng.random()
    cooldown = STOPPING_RULES.cooldown_minutes

    if roll < 0.55:
        return 0, None, "fresh"

    if roll < 0.77:
        minutes = rng.randint(cooldown + 5, cooldown + 300)
        return 1, (now - timedelta(minutes=minutes)).isoformat(), "eligible_retry"

    if roll < 0.87:
        minutes = rng.randint(2, max(3, cooldown - 2))
        return 1, (now - timedelta(minutes=minutes)).isoformat(), "in_cooldown"

    if roll < 0.95:
        count = rng.randint(STOPPING_RULES.max_retries, STOPPING_RULES.max_retries + 1)
        minutes = rng.randint(cooldown + 10, 600)
        return count, (now - timedelta(minutes=minutes)).isoformat(), "exhausted"

    minutes = rng.randint(cooldown + 5, 400)
    return 2, (now - timedelta(minutes=minutes)).isoformat(), "eligible_retry"


def generate_batch(
    size: int = 60,
    *,
    seed: Optional[int] = None,
    now: Optional[datetime] = None,
) -> List[PaymentRecord]:
    """Build `size` synthetic failed payments.

    Pass `seed` *and* `now` for a byte-identical batch — the tests rely on
    this to make assertions about the compliance mix stable. `seed` alone
    fixes every field except the timestamps, which are always relative to
    the moment of generation.
    """
    size = max(1, min(size, STOPPING_RULES.max_batch_size))
    rng = random.Random(seed)
    now = now or datetime.now(timezone.utc)

    batch: List[PaymentRecord] = []
    for i in range(size):
        scenario = rng.choice(FAILURE_SCENARIOS)
        retry_count, last_retry_at, _ = _retry_state(rng, now)

        # ~4% dust amounts (blocked by the recovery floor) and ~5% stale
        # payments (blocked by the 72-hour window) keep both rules live.
        if rng.random() < 0.04:
            amount = rng.choice(DUST_AMOUNTS)
        else:
            amount = rng.choice(AMOUNTS)

        if rng.random() < 0.05:
            age_hours = rng.uniform(
                STOPPING_RULES.max_age_hours + 2, STOPPING_RULES.max_age_hours + 60
            )
        else:
            age_hours = rng.uniform(0.2, min(11.0, STOPPING_RULES.max_age_hours - 1))

        created_at = now - timedelta(hours=age_hours)

        # A payment cannot have been retried before it existed.
        if last_retry_at and datetime.fromisoformat(last_retry_at) < created_at:
            last_retry_at = (created_at + timedelta(minutes=1)).isoformat()

        # Ids come from the seeded RNG, not uuid4 — otherwise `seed` would
        # reproduce every field *except* the identifiers, and the conversion
        # model (which is keyed on payment id) would not replay.
        batch.append(
            PaymentRecord(
                id=f"pay_{rng.getrandbits(64):016x}",
                order_id=f"order_{rng.getrandbits(64):016x}",
                amount=amount,
                currency="INR",
                method=scenario["method"],
                error_code=scenario["error_code"],
                error_description=scenario["error_description"],
                status=scenario["status"],
                created_at=created_at.isoformat(),
                retry_count=retry_count,
                last_retry_at=last_retry_at,
            )
        )

    rng.shuffle(batch)
    return batch
