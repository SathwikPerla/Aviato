"""Turning an *initiated* recovery into *confirmed money*.

Aviato reports two different numbers on purpose:

* **initiated** — the agent successfully created a recovery action.
* **confirmed** — the money actually arrived.

Only the second one is revenue, and the only thing allowed to set it is a
capture signal. In live mode that signal is a Razorpay webhook; in simulation
mode it is `settle_simulated()`. Both call `confirm()` below, so there is
exactly one code path that can mark money as recovered — which is what makes
the reported figure trustworthy.

The previous implementation matched a capture only against the recovery
*order* id, so `send_payment_link` and `send_recovery_link` recoveries could
never be confirmed: those store a `plink_…` id, and Razorpay's
`payment.captured` payload carries an `order_id`. `confirm()` therefore
matches on entity id, reference id *and* payment id, and `main.py` subscribes
to the payment-link events as well.

Held-out payments (the control group, see `holdout`) are never acted on, so
they have no recovery entity. They are confirmed only when a capture arrives
for their *original* order, which means the customer went back and paid on
their own. That is the number the incremental-recovery figure is measured
against. Treated rows also match on their original order, so a customer who
ignores the link but pays through the old checkout still counts as paid.
"""

from __future__ import annotations

from typing import Optional

from audit import log, utc_now
from database import fetch_all, fetch_one, write
from executor import cancel_payment_link, will_convert
from holdout import will_self_pay
from models import RecoveryStrategy


async def confirm(
    *,
    entity_id: Optional[str] = None,
    reference_id: Optional[str] = None,
    payment_id: Optional[str] = None,
    captured_amount: Optional[int] = None,
    source: str = "webhook",
    simulated: bool = False,
) -> Optional[dict]:
    """Mark one recovery row as confirmed (the customer's money arrived).

    Matches initiated recoveries and, on the original order, any row in the
    experiment (held out, or treated but never sent), so the lift sees every
    payer. Only `recovered = 1` rows count as Aviato's money in the totals.

    Returns the confirmed row, or None if nothing matched. Idempotent: a row
    already at `confirmed = 1` is left alone, so a webhook Razorpay delivers
    twice cannot double-count the money.
    """
    clauses, params = [], []
    if entity_id:
        clauses.append("razorpay_entity_id = ?")
        params.append(entity_id)
        # A capture on the payment's original order (customer paid through
        # the old checkout, or a held-out customer paid on their own).
        clauses.append("original_order_id = ?")
        params.append(entity_id)
    if reference_id:
        clauses.append("razorpay_reference_id = ?")
        params.append(reference_id)
    if payment_id:
        clauses.append("payment_id = ?")
        params.append(payment_id)

    if not clauses:
        return None

    row = await fetch_one(
        f"""SELECT * FROM recovery_results
            WHERE ({' OR '.join(clauses)})
              AND (recovered = 1 OR cohort IS NOT NULL)
              AND confirmed = 0
            ORDER BY recovered DESC, timestamp DESC
            LIMIT 1""",
        tuple(params),
    )
    if not row:
        return None

    # Never trust a webhook's amount over our own record if it is larger —
    # cap the confirmed amount at what we actually put into recovery.
    # Held-out rows placed nothing into recovery; cap them at face value.
    amount = row["amount"] or row["original_amount"] or 0
    if captured_amount is not None:
        amount = min(int(captured_amount), amount) if amount else int(captured_amount)

    async with write() as conn:
        cursor = await conn.execute(
            """UPDATE recovery_results
                  SET confirmed = 1,
                      confirmed_amount = ?,
                      settlement_status = 'confirmed'
                WHERE id = ? AND confirmed = 0""",
            (amount, row["id"]),
        )
        changed = cursor.rowcount

    if not changed:
        return None  # lost a race with another confirmation; already counted

    await log(
        row["payment_id"],
        "recovery_confirmed",
        batch_id=row["batch_id"],
        decision=row["strategy"],
        outcome="confirmed",
        details={
            "amount": amount,
            "razorpay_entity_id": row["razorpay_entity_id"],
            "source": source,
            "simulated": simulated,
        },
    )

    # Paid through the original order while Aviato's link is still open:
    # cancel the link so the customer cannot pay a second time through it.
    link = row.get("razorpay_entity_id")
    if (
        not simulated
        and entity_id
        and entity_id == row.get("original_order_id")
        and link
        and link != entity_id
    ):
        cancelled = await cancel_payment_link(link)
        await log(
            row["payment_id"],
            "link_cancelled",
            batch_id=row["batch_id"],
            decision=row["strategy"],
            outcome=cancelled,
            details={"razorpay_entity_id": link, "reason": "original order was paid"},
        )

    return {**row, "confirmed": 1, "confirmed_amount": amount}


#: Entities Razorpay can hand us, and how to pull the ids we match on.
def extract_capture(event: str, payload: dict) -> Optional[dict]:
    """Map a Razorpay webhook body to `confirm()` arguments.

    Returns None for events that do not represent captured money.
    """
    entities = payload.get("payload") or {}

    # `payment.authorized` is deliberately NOT here: authorised money is not
    # captured yet and Razorpay auto-refunds it if it is never captured.
    if event == "payment.captured":
        entity = (entities.get("payment") or {}).get("entity") or {}
        return {
            "entity_id": entity.get("order_id"),
            "reference_id": entity.get("invoice_id"),
            "captured_amount": entity.get("amount"),
        }

    if event in ("payment_link.paid", "payment_link.partially_paid"):
        entity = (entities.get("payment_link") or {}).get("entity") or {}
        return {
            "entity_id": entity.get("id"),
            "reference_id": entity.get("reference_id"),
            "captured_amount": entity.get("amount_paid") or entity.get("amount"),
        }

    if event == "order.paid":
        entity = (entities.get("order") or {}).get("entity") or {}
        return {
            "entity_id": entity.get("id"),
            "reference_id": entity.get("receipt"),
            "captured_amount": entity.get("amount_paid") or entity.get("amount"),
        }

    if event == "subscription.charged":
        entity = (entities.get("payment") or {}).get("entity") or {}
        return {
            "entity_id": entity.get("order_id"),
            "captured_amount": entity.get("amount"),
        }

    return None


async def settle_simulated(limit: int = 200) -> int:
    """Settle outstanding simulated recoveries against the conversion model.

    Called by the background scheduler. Mirrors what a webhook would do, so
    the confirmed figures in simulation mode exercise exactly the same
    reconciliation code as live mode — the only difference is which signal
    decides whether a given payment converted.

    Deterministic: `will_convert` is seeded from the payment id, so replaying
    a batch produces the same outcome rather than random drift.
    """
    rows = await fetch_all(
        """SELECT id, payment_id, batch_id, strategy, amount, retry_count,
                  cohort, fix_category, original_amount
             FROM recovery_results
            WHERE (recovered = 1 OR cohort = 'holdout')
              AND confirmed = 0
              AND simulated = 1
              AND settlement_status = 'pending'
            ORDER BY timestamp ASC
            LIMIT ?""",
        (max(1, limit),),
    )
    if not rows:
        return 0

    settled = 0
    for row in rows:
        if row["cohort"] == "holdout":
            settled += await _settle_held_out(row)
            continue

        try:
            strategy = RecoveryStrategy(row["strategy"])
        except ValueError:
            continue

        # `will_convert` needs the retry history and amount; reconstruct the
        # minimum shape it reads rather than re-fetching the whole payment.
        stub = _PaymentStub(
            id=row["payment_id"],
            amount=row["amount"] or 0,
            retry_count=row["retry_count"] or 0,
        )
        if not will_convert(strategy, stub):
            # Did not convert. It stays initiated-but-unconfirmed, which is
            # the honest representation: the action went out, no money came.
            # `confirmed` remains 0 so every SUM(confirmed) aggregate stays
            # correct; only the settlement status moves on.
            async with write() as conn:
                await conn.execute(
                    "UPDATE recovery_results SET settlement_status = 'lapsed' WHERE id = ?",
                    (row["id"],),
                )
            await log(
                row["payment_id"],
                "recovery_lapsed",
                batch_id=row["batch_id"],
                decision=row["strategy"],
                outcome="not_converted",
                details={
                    "simulated": True,
                    "note": "modelled conversion did not occur",
                },
            )
            continue

        result = await confirm(
            payment_id=row["payment_id"],
            captured_amount=row["amount"],
            source="simulation",
            simulated=True,
        )
        if result:
            settled += 1

    return settled


async def _settle_held_out(row: dict) -> int:
    """Simulation: did a held-out customer pay again on their own?

    Uses the labelled assumptions in `holdout.SELF_PAY_PRIORS`.
    """
    if will_self_pay(row["payment_id"], row["fix_category"]):
        result = await confirm(
            payment_id=row["payment_id"],
            captured_amount=row["original_amount"],
            source="simulation:self_pay",
            simulated=True,
        )
        return 1 if result else 0

    async with write() as conn:
        await conn.execute(
            "UPDATE recovery_results SET settlement_status = 'lapsed' WHERE id = ?",
            (row["id"],),
        )
    await log(
        row["payment_id"],
        "holdout_lapsed",
        batch_id=row["batch_id"],
        decision="holdout",
        outcome="not_paid",
        details={"simulated": True, "note": "modelled: did not pay on their own"},
    )
    return 0


class _PaymentStub:
    """Minimal duck-type for `will_convert` / `conversion_probability`."""

    __slots__ = ("id", "amount", "retry_count")

    def __init__(self, id: str, amount: int, retry_count: int):
        self.id = id
        self.amount = amount
        self.retry_count = retry_count

    @property
    def amount_inr(self) -> float:
        return self.amount / 100


__all__ = ["confirm", "extract_capture", "settle_simulated", "utc_now"]
