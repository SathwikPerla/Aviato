"""Step 3b of the loop — execute the intervention.

Two execution modes, one interface:

* **live**: creates a real Razorpay **payment link** for every action that
  needs the customer (retry on the same method, another method, a mandate
  fallback, a checkout recovery). For a one-time card or UPI payment the
  merchant cannot re-charge the customer alone; the customer has to approve
  it, so the link plus Aviato's own email (see `messaging`) is the retry.
  Mandates are different: Razorpay can re-debit a saved token
  (`POST /payments/create/recurring`) or retry through Subscriptions. Aviato
  does not do that yet, so for mandates the link is a fallback, not the
  native retry. Requires
  `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET`.
* **simulation** — models the same actions deterministically in-process.
  Nothing leaves the machine.

Simulation is the default when no Razorpay credentials are configured, which
means a fresh clone runs end-to-end with only an Anthropic key, and a
60-payment demo cannot accidentally create 60 live objects in someone's
Razorpay account.

Every simulated outcome is stamped `simulated=True`, stored in a `simulated`
column, and badged in the dashboard. The outcome is seeded from the payment
id, so the same batch replays to the same numbers instead of being random
noise — see `conversion_probability`.
"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from config import (
    IS_SIMULATION,
    RAZORPAY_KEY_ID,
    RAZORPAY_KEY_SECRET,
    RAZORPAY_TIMEOUT_SECONDS,
)
from models import (
    PaymentRecord,
    RecoveryDecision,
    RecoveryOutcome,
    RecoveryStrategy,
)

_BASE = "https://api.razorpay.com/v1"
_client: Optional[httpx.AsyncClient] = None
_client_lock = asyncio.Lock()

#: Expected conversion of an *initiated* recovery into captured money, by
#: strategy. These are the priors the simulator settles against; they are
#: deliberately conservative and roughly track published Indian PG recovery
#: benchmarks (a same-rail retry after a transient bank timeout recovers far
#: more often than an abandoned-cart nudge).
CONVERSION_PRIORS: dict[RecoveryStrategy, float] = {
    RecoveryStrategy.RETRY_SAME: 0.62,
    RecoveryStrategy.RETRY_MANDATE: 0.54,
    RecoveryStrategy.RETRY_ALTERNATE: 0.43,
    RecoveryStrategy.SEND_PAYMENT_LINK: 0.31,
    RecoveryStrategy.SEND_RECOVERY_LINK: 0.19,
    RecoveryStrategy.ESCALATE: 0.0,
    RecoveryStrategy.WRITE_OFF: 0.0,
}


def _seed(payment_id: str, salt: str = "") -> float:
    """Stable pseudo-random value in [0, 1) derived from the payment id."""
    digest = hashlib.sha256(f"{payment_id}|{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def conversion_probability(
    strategy: RecoveryStrategy, payment: PaymentRecord
) -> float:
    """Prior that an initiated action converts, adjusted for this payment.

    Two adjustments on top of the per-strategy prior, both mirroring real
    behaviour: each prior attempt reduces the odds, and very large amounts
    convert a little less readily than small ones.
    """
    base = CONVERSION_PRIORS.get(strategy, 0.0)
    if base <= 0:
        return 0.0

    base *= 0.78 ** payment.retry_count
    if payment.amount > 500_000:  # above ₹5,000
        base *= 0.86
    elif payment.amount < 50_000:  # below ₹500
        base *= 1.06

    return max(0.0, min(base, 0.95))


def will_convert(strategy: RecoveryStrategy, payment: PaymentRecord) -> bool:
    """Deterministic settle decision for simulation mode."""
    return _seed(payment.id, "convert") < conversion_probability(strategy, payment)


async def get_http_client() -> httpx.AsyncClient:
    """One pooled client for the process, instead of one per API call."""
    global _client
    if _client is None:
        async with _client_lock:
            if _client is None:
                _client = httpx.AsyncClient(
                    base_url=_BASE,
                    auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET),
                    timeout=httpx.Timeout(float(RAZORPAY_TIMEOUT_SECONDS)),
                    limits=httpx.Limits(
                        max_connections=10, max_keepalive_connections=5
                    ),
                    headers={"User-Agent": "aviato-recovery-agent/1.0"},
                )
    return _client


async def close_http_client() -> None:
    global _client
    if _client is not None:
        try:
            await _client.aclose()
        except Exception:  # pragma: no cover
            pass
        _client = None


class RazorpayError(RuntimeError):
    """A Razorpay call failed. `permanent` suppresses any retry."""

    def __init__(self, message: str, *, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


async def _post(path: str, payload: dict) -> dict:
    client = await get_http_client()
    try:
        response = await client.post(path, json=payload)
    except httpx.TimeoutException as exc:
        raise RazorpayError(f"Razorpay timed out after {RAZORPAY_TIMEOUT_SECONDS}s") from exc
    except httpx.HTTPError as exc:
        raise RazorpayError(f"Could not reach Razorpay: {exc}") from exc

    if response.status_code >= 400:
        # Surface Razorpay's own error description — it is far more useful in
        # the audit trail than a bare status code.
        detail = ""
        try:
            body = response.json()
            detail = (body.get("error") or {}).get("description") or str(body)[:200]
        except Exception:
            detail = (response.text or "")[:200]
        raise RazorpayError(
            f"Razorpay {response.status_code}: {detail}",
            permanent=400 <= response.status_code < 500 and response.status_code != 429,
        )

    return response.json()


def _expiry_timestamp(hours: int = 24) -> int:
    return int((datetime.now(timezone.utc) + timedelta(hours=hours)).timestamp())


def _receipt(prefix: str, payment: PaymentRecord) -> str:
    """Deterministic receipt so a replayed batch does not double-charge.

    Razorpay receipts are capped at 40 characters.
    """
    tail = hashlib.sha256(payment.id.encode()).hexdigest()[:10]
    return f"{prefix}_{payment.retry_count}_{tail}"[:40]


def _notes(payment: PaymentRecord, strategy: RecoveryStrategy) -> dict:
    return {
        "aviato_original_payment_id": payment.id,
        "aviato_original_order_id": payment.order_id,
        "aviato_strategy": strategy.value,
        "aviato_attempt": str(payment.retry_count + 1),
    }


#: Every action that needs the customer becomes a payment link plus a
#: message. The label says what the message asks the customer to do.
_LINK_LABEL: dict[RecoveryStrategy, str] = {
    RecoveryStrategy.RETRY_SAME: "Retry link (same method)",
    RecoveryStrategy.RETRY_ALTERNATE: "Retry link (another method)",
    RecoveryStrategy.SEND_PAYMENT_LINK: "Payment link",
    RecoveryStrategy.SEND_RECOVERY_LINK: "Checkout recovery link",
    RecoveryStrategy.RETRY_MANDATE: "Mandate fallback link",
}


async def order_already_paid(order_id: str) -> Optional[bool]:
    """Live check: does the original order already have a captured payment?

    True / False when Razorpay answered, None when it could not tell (the id
    is synthetic, unknown to this account, or the call failed). None means
    "proceed", because a wrong None only risks one extra message, while
    guessing True would silently drop money.
    """
    if IS_SIMULATION or not order_id or not order_id.startswith("order_"):
        return None
    if order_id.startswith("order_unlinked_"):
        return None
    client = await get_http_client()
    try:
        response = await client.get(f"/orders/{order_id}/payments")
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    try:
        items = response.json().get("items") or []
    except ValueError:
        return None
    return any(item.get("status") == "captured" for item in items)


async def cancel_payment_link(link_id: Optional[str]) -> str:
    """Cancel an Aviato payment link that is no longer needed.

    Used when the customer paid the original order after Aviato sent a link,
    so the open link cannot take a second payment. Razorpay only cancels a
    link still in the `created` state (`POST /payment_links/{id}/cancel`).
    Returns "cancelled", "skipped" (simulation, or not a real link) or
    "failed: <why>"; it never raises, because the money is already in.
    """
    if IS_SIMULATION or not link_id or not link_id.startswith("plink_"):
        return "skipped"
    if "_sim" in link_id:
        return "skipped"
    try:
        await _post(f"/payment_links/{link_id}/cancel", {})
    except RazorpayError as exc:
        return f"failed: {exc}"
    return "cancelled"


# ───────────────────────── Simulated actions ───────────────────────


def _simulated_id(prefix: str, payment: PaymentRecord, strategy: RecoveryStrategy) -> str:
    digest = hashlib.sha256(
        f"{payment.id}|{strategy.value}|{payment.retry_count}".encode()
    ).hexdigest()[:14]
    return f"{prefix}_sim{digest}"


def _simulate(payment: PaymentRecord, strategy: RecoveryStrategy) -> RecoveryOutcome:
    """Model one recovery action without any network call."""
    probability = conversion_probability(strategy, payment)

    if strategy is RecoveryStrategy.ESCALATE:
        return RecoveryOutcome(
            payment_id=payment.id,
            strategy=strategy,
            success=True,
            amount=0,
            details=(
                f"Escalated to the merchant queue for manual review "
                f"(₹{payment.amount_inr:,.0f}, {payment.retry_count} prior attempt(s))"
            ),
            simulated=True,
        )

    if strategy is RecoveryStrategy.WRITE_OFF:
        return RecoveryOutcome(
            payment_id=payment.id,
            strategy=strategy,
            success=True,
            amount=0,
            details=(
                f"Written off — ₹{payment.amount_inr:,.0f} after "
                f"{payment.retry_count} attempt(s). Logged, no further action."
            ),
            simulated=True,
        )

    if strategy in (
        RecoveryStrategy.SEND_PAYMENT_LINK,
        RecoveryStrategy.SEND_RECOVERY_LINK,
    ):
        link_id = _simulated_id("plink", payment, strategy)
        return RecoveryOutcome(
            payment_id=payment.id,
            strategy=strategy,
            success=True,
            amount=payment.amount,
            details=(
                f"[simulated] Payment link {link_id} issued for "
                f"₹{payment.amount_inr:,.0f}, 24h expiry — "
                f"{probability:.0%} modelled conversion"
            ),
            razorpay_entity_id=link_id,
            short_url=f"https://rzp.io/i/{link_id[-10:]}",
            simulated=True,
        )

    link_id = _simulated_id("plink", payment, strategy)
    return RecoveryOutcome(
        payment_id=payment.id,
        strategy=strategy,
        success=True,
        amount=payment.amount,
        details=(
            f"[simulated] {_LINK_LABEL.get(strategy, 'Recovery link')} {link_id} for "
            f"₹{payment.amount_inr:,.0f} (was {payment.method}), "
            f"{probability:.0%} modelled conversion"
        ),
        razorpay_entity_id=link_id,
        simulated=True,
    )


# ─────────────────────────── Live actions ──────────────────────────


async def _create_payment_link(
    payment: PaymentRecord, strategy: RecoveryStrategy
) -> RecoveryOutcome:
    payload: dict = {
        "amount": payment.amount,
        "currency": payment.currency,
        "description": f"Recovery for order {payment.order_id}"[:255],
        "reference_id": _receipt("rec", payment),
        "notes": _notes(payment, strategy),
        "expire_by": _expiry_timestamp(24),
    }

    # Aviato sends its own message (see `messaging`), in the customer's
    # language and inside quiet-hours and contact-cap rules. Razorpay's own
    # notifications stay off so the customer is never messaged twice.
    payload["notify"] = {"email": False, "sms": False}
    payload["reminder_enable"] = False

    link = await _post("/payment_links", payload)
    link_id = link.get("id", "unknown")
    short_url = link.get("short_url")

    return RecoveryOutcome(
        payment_id=payment.id,
        strategy=strategy,
        success=True,
        amount=payment.amount,
        details=(
            f"{_LINK_LABEL.get(strategy, 'Payment link')} {link_id} created"
            + (f": {short_url}" if short_url else "")
        ),
        razorpay_entity_id=link_id,
        razorpay_reference_id=payload["reference_id"],
        short_url=short_url,
        simulated=False,
    )


# ───────────────────────────── Dispatch ────────────────────────────


async def execute_recovery(
    decision: RecoveryDecision, payment: PaymentRecord
) -> RecoveryOutcome:
    """Carry out the chosen strategy. Never raises.

    A failure is returned as `success=False` with the reason in `details`, so
    the batch keeps going and the audit trail records exactly what went wrong.
    """
    strategy = decision.strategy

    try:
        if IS_SIMULATION:
            return _simulate(payment, strategy)

        if strategy is RecoveryStrategy.ESCALATE:
            return RecoveryOutcome(
                payment_id=payment.id,
                strategy=strategy,
                success=True,
                amount=0,
                details=(
                    f"Escalated to the merchant queue for manual review "
                    f"(₹{payment.amount_inr:,.0f}, "
                    f"{payment.retry_count} prior attempt(s))"
                ),
            )

        if strategy is RecoveryStrategy.WRITE_OFF:
            return RecoveryOutcome(
                payment_id=payment.id,
                strategy=strategy,
                success=True,
                amount=0,
                details=(
                    f"Written off — ₹{payment.amount_inr:,.0f} after "
                    f"{payment.retry_count} attempt(s). Logged, no further action."
                ),
            )

        if strategy in _LINK_LABEL:
            return await _create_payment_link(payment, strategy)

        return RecoveryOutcome(
            payment_id=payment.id,
            strategy=strategy,
            success=False,
            amount=0,
            details=f"No executor implemented for strategy {strategy.value!r}",
        )

    except RazorpayError as exc:
        return RecoveryOutcome(
            payment_id=payment.id,
            strategy=strategy,
            success=False,
            amount=0,
            details=f"Execution failed{' permanently' if exc.permanent else ''}: {exc}",
        )
    except Exception as exc:  # pragma: no cover - last-resort guard
        return RecoveryOutcome(
            payment_id=payment.id,
            strategy=strategy,
            success=False,
            amount=0,
            details=f"Execution failed unexpectedly: {type(exc).__name__}: {exc}",
        )
