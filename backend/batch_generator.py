"""Synthetic failed-payment batches for demos, tests and load runs.

Everything here is made up for testing. The error reasons are real Razorpay
values, but the customers, banks, amounts and the mix are invented.

The distributions here are the point: a batch that is 100% cleanly-recoverable
payments proves nothing. This generator deliberately produces a realistic mix
in which roughly a fifth of every batch is *blocked by a compliance rule* —
exhausted attempts, an active cooldown, a sub-₹15 amount, or a payment past
the 96-hour window — so every run exercises the stopping rules and the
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

#: The failure surface, as Razorpay reports it: rail, error code, the
#: structured reason / source / step Razorpay tells integrators to branch on
#: (values from https://razorpay.com/docs/errors/payments/list), and the
#: free-text description.
FAILURE_SCENARIOS: Tuple[dict, ...] = (
    {
        "method": "upi",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'payment_timed_out',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'Payment was not completed on time',
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'incorrect_pin',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'Payment failed because the UPI PIN entered was incorrect',
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": 'GATEWAY_ERROR',
        "error_reason": 'upi_app_technical_error',
        "error_source": 'gateway',
        "error_step": 'payment_authorization',
        "error_description": 'UPI app not responding, transaction not confirmed',
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'invalid_vpa',
        "error_source": 'customer',
        "error_step": 'payment_initiation',
        "error_description": 'Invalid VPA: payee address could not be resolved',
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'transaction_daily_limit_exceeded',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'Daily UPI limit exceeded',
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'card_declined',
        "error_source": 'issuer_bank',
        "error_step": 'payment_authorization',
        "error_description": 'Card declined by issuing bank',
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'insufficient_funds',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'Insufficient funds on the card',
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'incorrect_otp',
        "error_source": 'customer',
        "error_step": 'payment_authentication',
        "error_description": 'Payment failed because the OTP entered was incorrect',
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": 'GATEWAY_ERROR',
        "error_reason": 'issuer_technical_error',
        "error_source": 'issuer_bank',
        "error_step": 'payment_authorization',
        "error_description": 'Bank server timeout, transaction not processed',
        "status": "failed",
    },
    {
        "method": "netbanking",
        "error_code": 'GATEWAY_ERROR',
        "error_reason": 'bank_technical_error',
        "error_source": 'bank',
        "error_step": 'payment_authorization',
        "error_description": 'Bank gateway timed out',
        "status": "failed",
    },
    {
        "method": "netbanking",
        "error_code": 'GATEWAY_ERROR',
        "error_reason": 'bank_not_available',
        "error_source": 'bank',
        "error_step": 'payment_initiation',
        "error_description": 'Bank portal unavailable during peak hours',
        "status": "failed",
    },
    {
        "method": "netbanking",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'user_not_registered_for_netbanking',
        "error_source": 'customer',
        "error_step": 'payment_authentication',
        "error_description": 'Customer is not registered for netbanking',
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'payment_method_not_enabled',
        "error_source": 'business',
        "error_step": 'payment_initiation',
        "error_description": 'International cards are not enabled for this account',
        "status": "failed",
    },
    {
        "method": "emandate",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'mandate_creation_declined',
        "error_source": 'bank',
        "error_step": 'payment_authorization',
        "error_description": 'eMandate registration failed due to bank rejection',
        "status": "failed",
    },
    {
        "method": "nach",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'insufficient_funds',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'NACH debit failed: insufficient funds',
        "status": "failed",
    },
    {
        "method": "subscription",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'card_expired',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'Subscription renewal failed: card expired',
        "status": "failed",
    },
    {
        "method": "recurring",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": 'transaction_limit_exceeded',
        "error_source": 'customer',
        "error_step": 'payment_authorization',
        "error_description": 'Recurring payment failed: UPI mandate limit exceeded',
        "status": "failed",
    },
    {
        "method": "upi",
        "error_code": None,
        "error_reason": None,
        "error_source": None,
        "error_step": None,
        "error_description": 'Customer dropped off at the payment screen',
        "status": "created",
    },
    {
        "method": "card",
        "error_code": None,
        "error_reason": None,
        "error_source": None,
        "error_step": None,
        "error_description": 'Checkout opened, card details never submitted',
        "status": "created",
    },
)

#: Records exported from other systems (a CSV from a BI tool, another
#: gateway) often carry only a code and a free-text description. The rules
#: cannot read these; they are what the language model is for.
DESCRIPTION_ONLY_SCENARIOS: Tuple[dict, ...] = (
    {
        "method": "upi",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": None,
        "error_source": None,
        "error_step": None,
        "error_description": "Customer's bank declined the UPI debit, account frozen",
        "status": "failed",
    },
    {
        "method": "card",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": None,
        "error_source": None,
        "error_step": None,
        "error_description": 'Txn failed - CVV mismatch, customer can retry',
        "status": "failed",
    },
    {
        "method": "wallet",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": None,
        "error_source": None,
        "error_step": None,
        "error_description": 'Wallet balance too low to complete payment',
        "status": "failed",
    },
    {
        "method": "netbanking",
        "error_code": 'BAD_REQUEST_ERROR',
        "error_reason": None,
        "error_source": None,
        "error_step": None,
        "error_description": 'Payment could not be completed',
        "status": "failed",
    },
)

#: Share of a batch drawn from DESCRIPTION_ONLY_SCENARIOS.
DESCRIPTION_ONLY_SHARE = 0.15

BANKS: Tuple[str, ...] = ("HDFC", "ICICI", "SBI", "Axis", "Kotak")

#: Synthetic customers. Language drives the recovery message (en/hi/te).
CUSTOMERS: Tuple[Tuple[str, str], ...] = (
    ("Ramesh Kumar", "te"),
    ("Priya Sharma", "hi"),
    ("Ananya Reddy", "te"),
    ("Arjun Mehta", "en"),
    ("Sneha Iyer", "en"),
    ("Vikram Singh", "hi"),
    ("Lakshmi Rao", "te"),
    ("Rahul Verma", "hi"),
)


def _bank_for(rng: random.Random, scenario: dict) -> Optional[str]:
    """A plausible bank. Netbanking outages cluster on one bank, so the
    merchant report has a real pattern to find in synthetic data."""
    if scenario["method"] not in {"card", "netbanking", "upi", "emandate", "nach"}:
        return None
    if scenario.get("error_reason") in {"bank_technical_error", "bank_not_available"}:
        return "SBI" if rng.random() < 0.7 else rng.choice(BANKS)
    return rng.choice(BANKS)


#: Realistic Indian D2C ticket sizes, in paise. Long tail on purpose so the
#: strategy engine's amount tiers actually get exercised.
AMOUNTS: Tuple[int, ...] = (
    19_900, 29_900, 49_900, 59_900, 79_900, 99_900,
    119_900, 149_900, 199_900, 249_900, 299_900,
    499_900, 749_900, 999_900, 1_499_900,
)

#: Amounts below the ₹15 recovery floor — these must be blocked, not chased.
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
        if rng.random() < DESCRIPTION_ONLY_SHARE:
            scenario = rng.choice(DESCRIPTION_ONLY_SCENARIOS)
        else:
            scenario = rng.choice(FAILURE_SCENARIOS)
        name, language = rng.choice(CUSTOMERS)
        bank = _bank_for(rng, scenario)
        retry_count, last_retry_at, _ = _retry_state(rng, now)

        # ~4% dust amounts (blocked by the recovery floor) and ~5% stale
        # payments (blocked by the 96-hour window) keep both rules live.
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
                error_reason=scenario["error_reason"],
                error_source=scenario["error_source"],
                error_step=scenario["error_step"],
                status=scenario["status"],
                customer_name=name,
                customer_language=language,
                bank=bank,
                created_at=created_at.isoformat(),
                retry_count=retry_count,
                last_retry_at=last_retry_at,
            )
        )

    rng.shuffle(batch)
    return batch
