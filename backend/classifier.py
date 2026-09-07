"""Step 2 of the loop — diagnose.

Claude reads the Razorpay error code, the rail and the description, and
assigns one of seven failure classes with a confidence score and a one-line
rationale that goes straight into the audit trail.

The few-shot examples and the Razorpay domain guide live in the system block
so they are prompt-cached across the batch (see `claude_client`). The user
turn carries only the payment being classified.

If Claude is unreachable, `rule_based_fallback` classifies deterministically
from the same rules the prompt describes. A batch therefore degrades to
rule-based triage rather than failing outright — and the audit trail records
`fallback: true` so nobody mistakes it for a model decision.
"""

from __future__ import annotations

from claude_client import ModelUnavailable, structured
from models import ClassificationResult, ClaudeClassification, FailureClass, PaymentRecord

SYSTEM = """You are an expert payment failure analyst specialising in Indian digital payments on the Razorpay platform.

RAZORPAY ERROR CODE GUIDE:
- BAD_REQUEST_ERROR: Permanent failure from the bank or payment method side (declines, invalid VPA, rejected mandate)
- GATEWAY_ERROR: Transient infrastructure failure — bank/UPI gateway did not respond in time
- status=created with no error_code: Customer abandoned — they opened checkout but never paid

INDIAN PAYMENT METHOD CONTEXT:
- upi: Real-time payment via UPI apps (GPay, PhonePe, Paytm). Failures are often app-side timeouts or VPA issues.
- card: Debit/credit card. BAD_REQUEST_ERROR = bank decline. GATEWAY_ERROR = bank server down.
- netbanking: Net banking redirect. GATEWAY_ERROR = bank portal timeout (very common during peak hours).
- emandate: UPI AutoPay mandate registration. Failure = bank rejected mandate setup.
- nach: NACH direct debit for recurring payments. Failure = insufficient funds or bank rejection.
- subscription / recurring: Razorpay-managed recurring payment. Lapsed = card/UPI authorisation expired.

CLASSIFICATION RULES, in priority order:
1. status=created AND error_code is empty  -> checkout_abandon
2. method is emandate or nach              -> mandate_failure
3. method is subscription or recurring     -> subscription_lapse
4. method=upi AND any error                -> upi_failure
5. method=card AND BAD_REQUEST_ERROR       -> card_decline
6. GATEWAY_ERROR on netbanking or card     -> bank_timeout
7. Nothing above applies                   -> unknown

WORKED EXAMPLES:

Input: method=upi, error_code=BAD_REQUEST_ERROR, error_description="Payment failed due to UPI timeout", status=failed
-> failure_class=upi_failure, confidence=0.95
   "UPI BAD_REQUEST_ERROR with a timeout description confirms a UPI-side failure — the user's UPI app or NPCI routing did not complete the transaction."

Input: method=card, error_code=BAD_REQUEST_ERROR, error_description="Card declined by issuing bank", status=failed
-> failure_class=card_decline, confidence=0.97
   "Explicit issuing bank decline on a card payment — this is a permanent rejection, not a transient gateway issue."

Input: method=upi, error_code=none, error_description=none, status=created
-> failure_class=checkout_abandon, confidence=0.98
   "Payment was initialised (status=created) but never completed by the customer, with no error recorded — classic checkout drop-off."

Input: method=nach, error_code=BAD_REQUEST_ERROR, error_description="NACH debit failed: insufficient funds", status=failed
-> failure_class=mandate_failure, confidence=0.96
   "NACH debit rejection due to insufficient funds — the mandate exists but the debit execution failed on the bank side."

Input: method=netbanking, error_code=GATEWAY_ERROR, error_description="Bank gateway timed out", status=failed
-> failure_class=bank_timeout, confidence=0.91
   "GATEWAY_ERROR on netbanking confirms a bank portal timeout — a transient infrastructure issue, not a permanent decline."

Input: method=subscription, error_code=BAD_REQUEST_ERROR, error_description="Subscription renewal failed — card authentication expired", status=failed
-> failure_class=subscription_lapse, confidence=0.94
   "A managed subscription renewal failed because the stored card authorisation expired — the mandate needs re-authorising, not a simple retry."

Calibrate `confidence` honestly: above 0.9 when an explicit rule matches the
error code and rail, 0.6-0.8 when you are inferring from the description
alone, below 0.5 when the signal is genuinely ambiguous. Keep `reasoning` to
one sentence that names the specific signal you used."""

_USER = """Classify this failed payment.

- method: {method}
- error_code: {error_code}
- error_description: {error_description}
- status: {status}
- retry_count: {retry_count}
- amount: ₹{amount_inr:,.2f}"""


def rule_based_fallback(payment: PaymentRecord) -> FailureClass:
    """Deterministic mirror of the prompt's rule list.

    Used when the model is unreachable, and as the reference implementation
    the prompt's rules are written against.
    """
    method = (payment.method or "").lower()
    code = (payment.error_code or "").upper()
    status = (payment.status or "").lower()

    if status == "created" and not code:
        return FailureClass.CHECKOUT_ABANDON
    if method in {"emandate", "nach"}:
        return FailureClass.MANDATE_FAILURE
    if method in {"subscription", "recurring"}:
        return FailureClass.SUBSCRIPTION_LAPSE
    if method == "upi" and code:
        return FailureClass.UPI_FAILURE
    if method == "card" and code == "BAD_REQUEST_ERROR":
        return FailureClass.CARD_DECLINE
    if code == "GATEWAY_ERROR" and method in {"netbanking", "card"}:
        return FailureClass.BANK_TIMEOUT
    return FailureClass.UNKNOWN


async def classify_payment(payment: PaymentRecord) -> ClassificationResult:
    """Diagnose one payment. Never raises — falls back to the rule engine."""
    user = _USER.format(
        method=payment.method,
        error_code=payment.error_code or "none",
        error_description=payment.error_description or "none",
        status=payment.status,
        retry_count=payment.retry_count,
        amount_inr=payment.amount_inr,
    )

    try:
        verdict = await structured(
            system=SYSTEM,
            user=user,
            schema=ClaudeClassification,
            max_tokens=1024,
        )
        return ClassificationResult(
            payment_id=payment.id,
            failure_class=verdict.failure_class,
            confidence=verdict.confidence,
            reasoning=verdict.reasoning,
            fallback=False,
        )

    except ModelUnavailable as exc:
        failure_class = rule_based_fallback(payment)
        return ClassificationResult(
            payment_id=payment.id,
            failure_class=failure_class,
            confidence=0.55,
            reasoning=(
                f"Rule-based fallback — Claude was unavailable ({exc}). "
                f"Classified as {failure_class.value} from the error code and rail."
            ),
            fallback=True,
        )
