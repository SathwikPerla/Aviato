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
client-side. Every returned record starts at `retry_count=0`: Razorpay has
no notion of an Aviato retry, so a payment's history with *us* begins at the
moment we first see it, however many times the bank itself already
bounced it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Tuple

import httpx

from config import RAZORPAY_CONFIGURED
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

    return records, scanned
