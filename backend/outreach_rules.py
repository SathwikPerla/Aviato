"""Rules about *when* Aviato may act, checked after the action is chosen.

The compliance gate (`stopping_rules`) decides whether a payment may be
chased at all. These rules decide whether the chosen action may happen
*now*. A payment that fails one is deferred to the first allowed moment
through the same queue the cooldown rule uses, not dropped.

* **NPCI peak hours.** NPCI's UPI API circular of 21 May 2025 (in force from
  1 Aug 2025) allows UPI AutoPay debits only outside 10:00-13:00 and
  17:00-21:30 IST. Strictly it covers UPI AutoPay only: NACH runs on its own
  NPCI system and card eMandates fall under RBI's e-mandate framework.
  Aviato never issues a debit itself (a mandate recovery is a payment link
  plus a message), so it applies the window *conservatively* to every
  mandate recovery: any debit the merchant runs from it lands in an allowed
  window. A real automatic re-debit would also need RBI's pre-debit
  notification to the customer, which is out of scope here.
* **Quiet hours.** No customer messages at night. Default 21:00-09:00 IST;
  set `AVIATO_QUIET_HOURS=off` to disable it (for a night-time demo), or
  e.g. `22-8` to change it.
* **Contact cap.** At most one message to the same customer in 24 hours, so
  a customer with three failed payments is not sent three emails.

The NPCI limit on the *number* of mandate retries (1 attempt + 3 retries) is
enforced earlier, in the strategy policy, because it changes the action
(hand off to the merchant) rather than just the timing. It is an
approximation: `retry_count` counts Aviato's recovery attempts for a
payment, not the bank-side retries of one specific debit.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from models import GateResult, PaymentRecord, RecoveryStrategy, StoppingRule

IST = timezone(timedelta(hours=5, minutes=30))

#: NPCI UPI AutoPay non-execution windows, IST, as (start, end) in minutes
#: after midnight.
NPCI_PEAK_WINDOWS: Tuple[Tuple[int, int], ...] = ((10 * 60, 13 * 60), (17 * 60, 21 * 60 + 30))

#: Retries per mandate debit NPCI allows after the first attempt.
NPCI_MAX_MANDATE_RETRIES = 3

CONTACT_CAP_HOURS = 24

#: Actions that put a message in front of the customer.
MESSAGING_STRATEGIES = frozenset(
    {
        RecoveryStrategy.RETRY_SAME,
        RecoveryStrategy.RETRY_ALTERNATE,
        RecoveryStrategy.SEND_PAYMENT_LINK,
        RecoveryStrategy.SEND_RECOVERY_LINK,
        RecoveryStrategy.RETRY_MANDATE,
    }
)


def _parse_quiet_hours(raw: str) -> Optional[Tuple[int, int]]:
    """'21-9' -> (21, 9). 'off' / '' / malformed -> None (disabled)."""
    raw = (raw or "").strip().lower()
    if raw in {"", "off", "none", "false", "0"}:
        return None
    try:
        start, end = (int(part) for part in raw.split("-", 1))
    except ValueError:
        return None
    if not (0 <= start <= 23 and 0 <= end <= 23) or start == end:
        return None
    return start, end


def quiet_hours() -> Optional[Tuple[int, int]]:
    """Read at call time so tests and operators can change it."""
    return _parse_quiet_hours(os.getenv("AVIATO_QUIET_HOURS", "21-9"))


def _ist(now: Optional[datetime]) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(IST)


def minutes_until_npci_window_ends(now: Optional[datetime] = None) -> int:
    """0 if mandate debits are allowed now, else minutes until they are."""
    local = _ist(now)
    minute = local.hour * 60 + local.minute
    for start, end in NPCI_PEAK_WINDOWS:
        if start <= minute < end:
            return end - minute
    return 0


def minutes_until_quiet_hours_end(now: Optional[datetime] = None) -> int:
    """0 if messaging is allowed now, else minutes until it is."""
    window = quiet_hours()
    if window is None:
        return 0
    start, end = window
    local = _ist(now)
    minute = local.hour * 60 + local.minute
    start_m, end_m = start * 60, end * 60

    if start_m < end_m:  # same-day window, e.g. 13-15
        inside = start_m <= minute < end_m
        return end_m - minute if inside else 0

    # Overnight window, e.g. 21-9.
    if minute >= start_m:
        return (24 * 60 - minute) + end_m
    if minute < end_m:
        return end_m - minute
    return 0


def check_outreach(
    strategy: RecoveryStrategy,
    payment: PaymentRecord,
    *,
    contacted_recently: bool = False,
    now: Optional[datetime] = None,
) -> GateResult:
    """May this action happen now? `retry_after_minutes` says when it may."""
    if strategy is RecoveryStrategy.RETRY_MANDATE:
        wait = minutes_until_npci_window_ends(now)
        if wait:
            return GateResult(
                proceed=False,
                rule=StoppingRule.NPCI_PEAK_HOURS,
                reason=(
                    f"NPCI's UPI AutoPay rule bars debits 10:00-13:00 and "
                    f"17:00-21:30 IST (applied to every mandate rail, to be safe); "
                    f"deferred {wait} min to the next allowed window"
                ),
                retry_after_minutes=wait,
            )

    if strategy in MESSAGING_STRATEGIES:
        wait = minutes_until_quiet_hours_end(now)
        if wait:
            start, end = quiet_hours() or (0, 0)
            return GateResult(
                proceed=False,
                rule=StoppingRule.QUIET_HOURS,
                reason=(
                    f"No customer messages between {start:02d}:00 and "
                    f"{end:02d}:00 IST; deferred {wait} min"
                ),
                retry_after_minutes=wait,
            )
        if contacted_recently:
            return GateResult(
                proceed=False,
                rule=StoppingRule.CONTACT_CAP,
                reason=(
                    f"This customer was already contacted in the last "
                    f"{CONTACT_CAP_HOURS}h; not messaging them again yet"
                ),
                retry_after_minutes=CONTACT_CAP_HOURS * 60,
            )

    return GateResult(proceed=True, rule=StoppingRule.NONE, reason="Allowed now")


def contact_key(payment: PaymentRecord) -> Optional[str]:
    """Who a message would reach. None when there is no contact on file."""
    if payment.customer_email:
        return f"email:{payment.customer_email.strip().lower()}"
    if payment.customer_contact:
        digits = "".join(ch for ch in payment.customer_contact if ch.isdigit())
        return f"phone:{digits[-10:]}" if digits else None
    return None
