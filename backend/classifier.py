"""Step 2 of the loop: diagnose.

Rules first, model second.

1. **Rules.** Razorpay returns a structured `error_reason` (e.g.
   `insufficient_funds`, `incorrect_otp`, `bank_technical_error`) and tells
   integrators to branch on it. `reason_table.py` maps every published reason
   to a *fix category*: who has to do what before the money can arrive. When
   the reason is known, or the record is unambiguous without one (an
   abandoned checkout, a mandate rail, a `GATEWAY_ERROR`), the rules decide.
   No model call, no cost, fully reproducible.

2. **Claude**, only for what the rules cannot read: no reason at all and a
   free-text description (typical of CSV exports from other systems), or a
   reason Razorpay added after this table was written. Claude reads the
   description and returns a failure class *and* fix category, validated
   against a Pydantic schema.

3. **Fallback.** If Claude is needed but unreachable, the original
   code-and-rail rules give the class and the fix stays `unclear`, which the
   strategy step handles conservatively. The audit trail records which of the
   three paths diagnosed every payment (`diagnosed_by`).
"""

from __future__ import annotations

from typing import Optional

from claude_client import ModelUnavailable, structured
from models import (
    ClassificationResult,
    ClaudeClassification,
    FailureClass,
    FixCategory,
    PaymentRecord,
)
from reason_table import (
    FIX_LABELS,
    MANDATE_NEEDS_NEW_REGISTRATION,
    MANDATE_RETRY_LATER,
    fix_for_reason,
)

_MANDATE_RAILS = {"emandate", "nach"}
_SUBSCRIPTION_RAILS = {"subscription", "recurring"}


# ───────────────────────────── Rules ───────────────────────────────


def rule_based_fallback(payment: PaymentRecord) -> FailureClass:
    """The original code-and-rail rules: which kind of payment failed.

    Used when neither the reason table nor Claude can diagnose a payment.
    """
    method = (payment.method or "").lower()
    code = (payment.error_code or "").upper()
    status = (payment.status or "").lower()

    if status == "created" and not code:
        return FailureClass.CHECKOUT_ABANDON
    if method in _MANDATE_RAILS:
        return FailureClass.MANDATE_FAILURE
    if method in _SUBSCRIPTION_RAILS:
        return FailureClass.SUBSCRIPTION_LAPSE
    if method == "upi" and code:
        return FailureClass.UPI_FAILURE
    if method == "card" and code == "BAD_REQUEST_ERROR":
        return FailureClass.CARD_DECLINE
    if code == "GATEWAY_ERROR" and method in {"netbanking", "card"}:
        return FailureClass.BANK_TIMEOUT
    return FailureClass.UNKNOWN


def class_for(payment: PaymentRecord, fix: FixCategory) -> FailureClass:
    """Failure class from the rail plus an already-known fix category."""
    method = (payment.method or "").lower()

    if fix is FixCategory.DROPPED:
        return FailureClass.CHECKOUT_ABANDON
    if method in _MANDATE_RAILS:
        return FailureClass.MANDATE_FAILURE
    if method in _SUBSCRIPTION_RAILS:
        return FailureClass.SUBSCRIPTION_LAPSE
    if fix is FixCategory.MERCHANT:
        return FailureClass.MERCHANT_CONFIG
    if method == "upi":
        return FailureClass.UPI_FAILURE
    if method == "card":
        return (
            FailureClass.BANK_TIMEOUT
            if fix is FixCategory.TEMPORARY
            else FailureClass.CARD_DECLINE
        )
    if method == "netbanking":
        return (
            FailureClass.BANK_TIMEOUT
            if fix is FixCategory.TEMPORARY
            else FailureClass.BANK_DECLINE
        )
    if fix is FixCategory.TEMPORARY:
        return FailureClass.BANK_TIMEOUT
    return FailureClass.UNKNOWN


def diagnose_by_rules(payment: PaymentRecord) -> Optional[ClassificationResult]:
    """Diagnose from Razorpay's structured fields, or None if they cannot.

    Returning None is the only way a payment reaches the language model.
    """
    reason = payment.error_reason
    code = (payment.error_code or "").upper()
    status = (payment.status or "").lower()
    method = (payment.method or "").lower()

    fix: Optional[FixCategory] = None
    confidence = 0.0
    why = ""

    known = fix_for_reason(reason)
    on_mandate = method in _MANDATE_RAILS | _SUBSCRIPTION_RAILS
    if known is not None and on_mandate and (
        reason in MANDATE_NEEDS_NEW_REGISTRATION
        or reason in MANDATE_RETRY_LATER
        or known == FixCategory.TEMPORARY.value
    ):
        # On a mandate rail the rail decides first: a short-of-funds or
        # temporary failure means "debit the same mandate again later",
        # not "switch method"; a registration failure means a new mandate.
        fix, confidence = FixCategory.MANDATE, 0.9
        if reason in MANDATE_NEEDS_NEW_REGISTRATION:
            why = (
                f"Razorpay reason '{reason}' on the '{method}' rail: the mandate "
                f"was never set up or is broken, so the customer must approve a new one."
            )
        else:
            why = (
                f"Razorpay reason '{reason}' on the '{method}' rail: the mandate "
                f"is fine and the debit can be tried again later."
            )
    elif known is not None:
        fix = FixCategory(known)
        confidence = 0.95
        source = f", source: {payment.error_source}" if payment.error_source else ""
        why = (
            f"Razorpay reason '{reason}'{source} means: "
            f"{FIX_LABELS[fix.value].lower()}."
        )
    elif not reason:
        if status == "created" and not code:
            fix, confidence = FixCategory.DROPPED, 0.95
            why = "Checkout was opened (status=created) but never paid, with no error."
        elif method in _MANDATE_RAILS | _SUBSCRIPTION_RAILS:
            fix, confidence = FixCategory.MANDATE, 0.8
            why = f"Recurring debit on the '{method}' rail failed."
        elif code == "GATEWAY_ERROR":
            fix, confidence = FixCategory.TEMPORARY, 0.8
            why = "GATEWAY_ERROR is a bank or gateway side failure, not a decline."

    if fix is None:
        return None

    return ClassificationResult(
        payment_id=payment.id,
        failure_class=class_for(payment, fix),
        fix_category=fix,
        confidence=confidence,
        reasoning=why,
        diagnosed_by="rules",
    )


# ───────────────────────────── Claude ──────────────────────────────

SYSTEM = """You diagnose failed Indian online payments (Razorpay) that simple rules could not read.

You only see payments where Razorpay's structured `error_reason` is missing
or unfamiliar, so you must judge mainly from the rail, the error code and the
free-text description. Return two things:

failure_class: which kind of payment failed
- upi_failure: any UPI failure
- card_decline: a card payment the bank or card refused
- bank_timeout: card or netbanking failed because a bank or gateway was down or slow
- bank_decline: netbanking payment the bank refused (limits, account problem)
- checkout_abandon: checkout opened, customer never paid
- mandate_failure: NACH / eMandate / UPI AutoPay debit failed
- subscription_lapse: a managed subscription renewal failed
- merchant_config: the merchant's own setup blocked it (method not enabled, bad order data)
- unknown: none of these

fix_category: who must do what before the money can arrive
- temporary_glitch: bank, gateway or app hiccup. The same method will likely work later.
- customer_mistake: wrong OTP, PIN, CVV or UPI ID, cancelled, or timed out on the customer side. Same method, entered again.
- needs_other_method: this card, account or UPI ID cannot pay (funds, limits, blocked, expired). Offer another method.
- merchant_setup: the merchant must change their configuration. Contacting the customer will not help.
- mandate_issue: problem with a recurring mandate.
- customer_dropped: customer left checkout.
- unclear: the description genuinely does not say.

EXAMPLES

method=upi, error_code=BAD_REQUEST_ERROR, description="Payment failed due to UPI timeout"
-> upi_failure, customer_mistake, 0.7
   "A UPI timeout usually means the customer did not approve in their app in time, so the same UPI ID can be tried again."

method=card, error_code=BAD_REQUEST_ERROR, description="Insufficient funds on the card"
-> card_decline, needs_other_method, 0.85
   "The card has no balance, so retrying it will fail; the customer needs another card or method."

method=netbanking, error_code=BAD_REQUEST_ERROR, description="Daily transfer limit reached"
-> bank_decline, needs_other_method, 0.8
   "The bank account hit its daily limit, so another method or tomorrow is needed."

method=card, error_code=BAD_REQUEST_ERROR, description="Payment method not enabled for this account"
-> merchant_config, merchant_setup, 0.85
   "The merchant has not enabled this method; the merchant must fix their settings."

method=wallet, error_code=BAD_REQUEST_ERROR, description="Transaction could not be completed"
-> unknown, unclear, 0.4
   "The description gives no cause."

Calibrate confidence honestly: 0.8-0.9 when the description names a clear
cause, 0.5-0.7 when you are inferring, below 0.5 when it says nothing. Keep
`reasoning` to one plain sentence naming the words you relied on."""

_USER = """Diagnose this failed payment.

- method: {method}
- error_code: {error_code}
- error_reason: {error_reason}
- error_source: {error_source}
- error_description: {error_description}
- status: {status}
- retry_count: {retry_count}
- amount: ₹{amount_inr:,.2f}"""


async def classify_payment(payment: PaymentRecord) -> ClassificationResult:
    """Diagnose one payment. Never raises."""
    by_rules = diagnose_by_rules(payment)
    if by_rules is not None:
        return by_rules

    user = _USER.format(
        method=payment.method,
        error_code=payment.error_code or "none",
        error_reason=payment.error_reason or "none",
        error_source=payment.error_source or "none",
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
    except ModelUnavailable as exc:
        failure_class = rule_based_fallback(payment)
        return ClassificationResult(
            payment_id=payment.id,
            failure_class=failure_class,
            fix_category=FixCategory.UNCLEAR,
            confidence=0.55,
            reasoning=(
                f"Rules could not read this payment and Claude was unavailable "
                f"({exc}). Classified as {failure_class.value} from the error "
                f"code and rail; the fix is unclear."
            ),
            diagnosed_by="fallback",
            fallback=True,
        )

    # The model may not invent "already paid": only Razorpay's own reason or
    # a live order lookup can say that, and both are handled before this.
    fix = verdict.fix_category
    if fix in (FixCategory.ALREADY_PAID, FixCategory.PENDING):
        fix = FixCategory.UNCLEAR

    return ClassificationResult(
        payment_id=payment.id,
        failure_class=verdict.failure_class,
        fix_category=fix,
        confidence=verdict.confidence,
        reasoning=verdict.reasoning,
        diagnosed_by="ai",
        fallback=False,
    )
