"""Step 0 of the loop — source real failed payments from the merchant's own
Razorpay account.

This is the third way a batch enters Aviato, alongside the synthetic
generator (`batch_generator.py`, for demos) and an operator's own CSV/JSON
(`CustomBatchRequest`, for data Aviato doesn't have API access to). This is
the one that makes the other two optional: point Aviato at a real Razorpay
account and it recovers real failed payments, not a generated stand-in for
them.

Razorpay's `GET /payments` has no server-side status filter, so this walks
recent pages newest-first and keeps only `failed` / `created` (checkout
opened, never completed) payments — the two states this agent can act on —
client-side.

Retry history comes from Aviato's own database (`with_retry_history`):
Razorpay has no notion of an Aviato retry, so `retry_count` is how many
recovery actions Aviato has already initiated for this payment and
`last_retry_at` is when it last did. Without this, the attempt ceiling and
the cooldown could never fire on real data, because every import would look
like a first attempt.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Tuple

import httpx

from config import RAZORPAY_CONFIGURED
from database import fetch_all
from executor import RazorpayError, get_http_client
from models import PaymentRecord

#: Payment statuses worth recovering. `authorized` (captured pending
#: settlement) and `captured` are already money in hand — out of scope here.
_RECOVERABLE_STATUSES = {"failed", "created"}

_PAGE_SIZE = 100  # Razorpay's own per-request cap on GET /payments
_MAX_PAGES_SCANNED = 5  # bounds worst-case latency/API usage on a quiet account


async def _get(path: str, params: dict) -> dict:
    client = await get_http_client()
    try:
        response = await client.get(path, params=params)
    except httpx.TimeoutException as exc:
        raise RazorpayError("Razorpay timed out while listing payments") from exc
    except httpx.HTTPError as exc:
        raise RazorpayError(f"Could not reach Razorpay: {exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            body = response.json()
            detail = (body.get("error") or {}).get("description") or str(body)[:200]
        except Exception:
            detail = (response.text or "")[:200]
        raise RazorpayError(f"Razorpay {response.status_code}: {detail}", permanent=True)

    return response.json()


def _to_record(item: dict) -> PaymentRecord:
    created_at = datetime.fromtimestamp(item["created_at"], tz=timezone.utc).isoformat()
    order_id = item.get("order_id") or f"order_unlinked_{item['id']}"
    contact = (item.get("contact") or "").strip() or None
    email = (item.get("email") or "").strip() or None
    return PaymentRecord(
        id=item["id"],
        order_id=order_id,
        amount=item["amount"],
        currency=item.get("currency", "INR"),
        method=item.get("method") or "unknown",
        error_code=item.get("error_code"),
        error_description=item.get("error_description"),
        error_reason=item.get("error_reason"),
        error_source=item.get("error_source"),
        error_step=item.get("error_step"),
        bank=item.get("bank"),
        status=item["status"],
        created_at=created_at,
        retry_count=0,
        last_retry_at=None,
        customer_email=email,
        customer_contact=contact,
    )


async def fetch_recoverable_payments(limit: int) -> Tuple[List[PaymentRecord], int]:
    """Pull the merchant's own recent failed/abandoned payments.

    Returns `(records, scanned)`. Surfacing `scanned` lets the caller say
    "checked your last 240 payments, 6 were recoverable" instead of an empty
    list that a healthy account (nothing failing) is indistinguishable from
    a broken integration on.
    """
    if not RAZORPAY_CONFIGURED:
        raise RazorpayError(
            "Razorpay credentials are not configured — set RAZORPAY_KEY_ID "
            "and RAZORPAY_KEY_SECRET to ingest real payments",
            permanent=True,
        )

    records: List[PaymentRecord] = []
    seen_ids: set[str] = set()
    scanned = 0

    for page in range(_MAX_PAGES_SCANNED):
        if len(records) >= limit:
            break
        body = await _get("/payments", {"count": _PAGE_SIZE, "skip": page * _PAGE_SIZE})
        items = body.get("items", [])
        if not items:
            break
        scanned += len(items)

        for item in items:
            if item.get("status") not in _RECOVERABLE_STATUSES:
                continue
            item_id = item.get("id")
            if not item_id or item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            try:
                records.append(_to_record(item))
            except Exception:
                # A malformed upstream record must not sink the whole ingest.
                continue
            if len(records) >= limit:
                break

        if len(items) < _PAGE_SIZE:
            break  # reached the end of the merchant's payment history

    return await with_retry_history(records), scanned


async def with_retry_history(records: List[PaymentRecord]) -> List[PaymentRecord]:
    """Fill retry_count / last_retry_at from Aviato's own past actions.

    Payments already in the control group are dropped from the result.
    """
    if not records:
        return records
    ids = [r.id for r in records]
    placeholders = ",".join("?" for _ in ids)
    rows = await fetch_all(
        f"""SELECT payment_id, COUNT(*) AS attempts, MAX(timestamp) AS last_at
              FROM recovery_results
             WHERE recovered = 1 AND payment_id IN ({placeholders})
             GROUP BY payment_id""",
        tuple(ids),
    )
    history = {row["payment_id"]: row for row in rows}
    # A held-out payment stays in the control group: importing it again must
    # not add a second holdout row (or, worse, contact the customer).
    held = {
        row["payment_id"]
        for row in await fetch_all(
            f"""SELECT DISTINCT payment_id FROM recovery_results
                 WHERE cohort = 'holdout' AND payment_id IN ({placeholders})""",
            tuple(ids),
        )
    }
    out = []
    for record in records:
        if record.id in held:
            continue
        past = history.get(record.id)
        if past:
            record = record.model_copy(
                update={"retry_count": past["attempts"], "last_retry_at": past["last_at"]}
            )
        out.append(record)
    return out
