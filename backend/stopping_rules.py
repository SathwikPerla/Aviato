"""Step 1 of the loop — the compliance gate.

This runs *before* any model call and before any outbound payment action. A
payment that fails the gate costs nothing and touches nothing; the block is
written to the audit trail with the specific rule that fired.

Four rules:
  1. max_retries      — never attempt more than N times
  2. cooldown         — leave at least N minutes between attempts
  3. min_amount       — do not chase amounts below the recovery floor
  4. recovery_window  — stop entirely after N hours

Timezone correctness matters here
---------------------------------
Timestamps reach this module from two very different sources: the synthetic
generator (naive local ISO) and operator-supplied JSON/CSV (usually
`...Z`-suffixed UTC from `Date.toISOString()`). Subtracting a naive datetime
from an aware one raises `TypeError`, and the previous implementation caught
that and continued — so on real, timezone-qualified data the cooldown and
recovery-window rules silently never fired. `_parse_ts` normalises every
input to aware UTC so all four rules apply to every input shape, and an
unparseable timestamp now blocks the payment rather than waving it through.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from config import STOPPING_RULES
from models import GateResult, PaymentRecord, StoppingRule


def _parse_ts(raw: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp to aware UTC, or None if unusable.

    Accepts a trailing `Z`, an explicit offset, or no offset at all (treated
    as UTC, which is what both of our producers mean).
    """
    if not raw or not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def check_stopping_rules(
    payment: PaymentRecord, *, now: Optional[datetime] = None
) -> GateResult:
    """Evaluate all four rules. `now` is injectable for tests."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    rules = STOPPING_RULES

    # ── Rule 0: already paid ───────────────────────────────────────
    # Razorpay's own reason says the order has been paid. Chasing it would
    # ask the customer to pay twice.
    if (payment.error_reason or "") == "order_already_paid":
        return GateResult(
            proceed=False,
            rule=StoppingRule.ALREADY_PAID,
            reason="Razorpay reports this order is already paid; nothing to recover",
        )

    # ── Rule 1: attempt ceiling ────────────────────────────────────
    if payment.retry_count >= rules.max_retries:
        return GateResult(
            proceed=False,
            rule=StoppingRule.MAX_RETRIES,
            reason=(
                f"Attempt ceiling reached ({payment.retry_count}/"
                f"{rules.max_retries}) — handing off to the merchant instead "
                f"of retrying again"
            ),
        )

    # ── Rule 2: cooldown between attempts ──────────────────────────
    if payment.retry_count > 0 and payment.last_retry_at:
        last = _parse_ts(payment.last_retry_at)
        if last is None:
            return GateResult(
                proceed=False,
                rule=StoppingRule.INVALID_RECORD,
                reason=(
                    f"last_retry_at is not a valid ISO-8601 timestamp "
                    f"({payment.last_retry_at!r}) — cannot prove the cooldown "
                    f"has elapsed, so the attempt is refused"
                ),
            )

        minutes_since = (current - last).total_seconds() / 60
        if minutes_since < 0:
            return GateResult(
                proceed=False,
                rule=StoppingRule.INVALID_RECORD,
                reason=(
                    "last_retry_at is in the future — refusing to act on a "
                    "record with an inconsistent clock"
                ),
            )

        if minutes_since < rules.cooldown_minutes:
            remaining = max(1, int(round(rules.cooldown_minutes - minutes_since)))
            return GateResult(
                proceed=False,
                rule=StoppingRule.COOLDOWN,
                reason=(
                    f"Cooldown active — last attempt was {int(minutes_since)}m "
                    f"ago, {remaining}m of the {rules.cooldown_minutes}m window "
                    f"remains"
                ),
                retry_after_minutes=remaining,
            )

    # ── Rule 3: recovery floor ─────────────────────────────────────
    if payment.amount < rules.min_amount_paise:
        return GateResult(
            proceed=False,
            rule=StoppingRule.MIN_AMOUNT,
            reason=(
                f"₹{payment.amount / 100:,.2f} is below the ₹"
                f"{rules.min_amount_paise / 100:,.2f} recovery floor — the cost "
                f"of chasing it exceeds the amount"
            ),
        )

    # ── Rule 4: recovery window ────────────────────────────────────
    created = _parse_ts(payment.created_at)
    if created is None:
        return GateResult(
            proceed=False,
            rule=StoppingRule.INVALID_RECORD,
            reason=(
                f"created_at is not a valid ISO-8601 timestamp "
                f"({payment.created_at!r}) — cannot prove the payment is inside "
                f"the recovery window"
            ),
        )

    age_hours = (current - created).total_seconds() / 3600
    if age_hours > rules.max_age_hours:
        return GateResult(
            proceed=False,
            rule=StoppingRule.RECOVERY_WINDOW,
            reason=(
                f"Payment is {age_hours:,.1f}h old — past the "
                f"{rules.max_age_hours}h recovery window"
            ),
        )

    return GateResult(
        proceed=True,
        rule=StoppingRule.NONE,
        reason=(
            f"Cleared all four rules — attempt {payment.retry_count + 1}/"
            f"{rules.max_retries}, {age_hours:,.1f}h old, "
            f"₹{payment.amount / 100:,.2f}"
        ),
    )
