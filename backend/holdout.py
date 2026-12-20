"""Holdout group: proving recovery actually helped.

Some customers whose payment failed come back and pay on their own. If
Aviato counted every payment that eventually arrived as "recovered", it would
take credit for money it did nothing for. So a fixed share of eligible
payments (default 20%, `AVIATO_HOLDOUT_PERCENT`) is held out: diagnosed and
logged, but never contacted.

    incremental recovery = paid rate (treated) - paid rate (held out)

A held-out payment counts as paid only when Razorpay later confirms a
capture on the payment's *original* order (the customer went back and paid
by themselves). In simulation mode that self-payment is modelled with the
`SELF_PAY_PRIORS` below, which are assumptions, not measurements, and the
dashboard labels them so.

Assignment is a hash of the payment id, so it is random across payments but
stable: replaying a batch puts every payment in the same group again.

The interval is Newcombe's 95% hybrid score interval on the difference of two
proportions (sound at small groups and low rates, unlike the plain normal
one). With fewer than `MIN_GROUP_SIZE` payments in either group the verdict
is "not enough data yet".
"""

from __future__ import annotations

import hashlib
import math
import os
from typing import Dict, Iterable, Optional

HOLDOUT = "holdout"
TREATED = "treated"

#: Below this many payments in either group, no verdict is given.
MIN_GROUP_SIZE = 30

#: Simulation only. Chance a customer pays again on their own, with no
#: message, by fix category. Assumptions chosen to be plausible and
#: conservative; they are NOT measured data.
SELF_PAY_PRIORS: Dict[str, float] = {
    "temporary_glitch": 0.22,
    "customer_mistake": 0.18,
    "needs_other_method": 0.07,
    "customer_dropped": 0.05,
    "mandate_issue": 0.10,
    "merchant_setup": 0.0,
    "unclear": 0.06,
}


def holdout_percent() -> float:
    """Share of eligible payments held out, 0-50. Read at call time."""
    raw = os.getenv("AVIATO_HOLDOUT_PERCENT", "20").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 20.0
    return max(0.0, min(value, 50.0))


def _unit(payment_id: str, salt: str) -> float:
    digest = hashlib.sha256(f"{payment_id}|{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def assign_cohort(payment_id: str, percent: Optional[float] = None) -> str:
    """'holdout' or 'treated', stable for a given payment id."""
    pct = holdout_percent() if percent is None else percent
    return HOLDOUT if _unit(payment_id, "holdout") < pct / 100 else TREATED


def will_self_pay(payment_id: str, fix_category: Optional[str]) -> bool:
    """Simulation: does this held-out customer pay on their own?"""
    prior = SELF_PAY_PRIORS.get(fix_category or "unclear", SELF_PAY_PRIORS["unclear"])
    return _unit(payment_id, "self_pay") < prior


def wilson_interval(paid: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for one proportion (sound at small n and rates)."""
    if n == 0:
        return 0.0, 1.0
    p = paid / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def newcombe_interval(t_paid: int, t_n: int, h_paid: int, h_n: int) -> tuple[float, float]:
    """Newcombe's hybrid score interval for a difference of two proportions.

    Newcombe (1998), method 10: built from the two Wilson intervals. Unlike
    the plain normal (Wald) interval it does not collapse to zero width when
    a group has 0 or all payers, which is common at n around 30.
    """
    p1, p2 = t_paid / t_n, h_paid / h_n
    l1, u1 = wilson_interval(t_paid, t_n)
    l2, u2 = wilson_interval(h_paid, h_n)
    d = p1 - p2
    low = d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2)
    high = d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2)
    return low, high


def lift_report(rows: Iterable[dict]) -> dict:
    """Incremental recovery from cohort rows.

    Each row needs `cohort`, `confirmed` (0/1) and `original_amount` (paise).
    """
    groups = {TREATED: {"n": 0, "paid": 0, "amount": 0}, HOLDOUT: {"n": 0, "paid": 0, "amount": 0}}
    for row in rows:
        cohort = row.get("cohort")
        if cohort not in groups:
            continue
        g = groups[cohort]
        g["n"] += 1
        g["amount"] += int(row.get("original_amount") or 0)
        if row.get("confirmed"):
            g["paid"] += 1

    t, h = groups[TREATED], groups[HOLDOUT]
    t_rate = t["paid"] / t["n"] if t["n"] else 0.0
    h_rate = h["paid"] / h["n"] if h["n"] else 0.0
    lift = t_rate - h_rate

    enough = t["n"] >= MIN_GROUP_SIZE and h["n"] >= MIN_GROUP_SIZE
    low = high = None
    verdict = "not_enough_data"
    if t["n"] and h["n"]:
        low, high = newcombe_interval(t["paid"], t["n"], h["paid"], h["n"])
        if enough:
            if low > 0:
                verdict = "helped"
            elif high < 0:
                verdict = "hurt"
            else:
                verdict = "no_clear_difference"

    # Rupees Aviato can honestly claim: the lift applied to what it chased.
    incremental_paise = int(round(max(lift, 0.0) * t["amount"])) if enough else 0

    return {
        "holdout_percent": holdout_percent(),
        "min_group_size": MIN_GROUP_SIZE,
        "treated": {**t, "rate": round(t_rate, 4)},
        "holdout": {**h, "rate": round(h_rate, 4)},
        "lift": round(lift, 4),
        "interval_95": [round(low, 4), round(high, 4)] if low is not None else None,
        "verdict": verdict,
        "incremental_amount": incremental_paise,
    }
