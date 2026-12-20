"""Razorpay `error_reason` -> what it means for recovery.

Razorpay's docs say to branch on `error.reason` and `error.source`, never on
the free-text description (its wording changes between releases). Every
reason below is copied from Razorpay's published payment error list:
https://razorpay.com/docs/errors/payments/list

Each reason maps to a *fix category*: who has to do what before this money
can arrive. That, not the payment rail, is what decides the recovery action.

    temporary_glitch    bank / gateway / app side hiccup. Same method, later.
    customer_mistake    wrong OTP, PIN, CVV, VPA... Same method, typed again.
    needs_other_method  this card / account / UPI ID cannot pay. Offer another.
    merchant_setup      the merchant's own configuration blocked it. A human
                        at the merchant must fix it; messaging the customer
                        would only fail again.
    mandate_issue       recurring mandate problem (NACH, UPI AutoPay, eMandate).
    already_paid        the order is already paid. Do nothing.
    still_pending       not a failure yet: the payment may still complete
                        (pending, awaiting a corporate approver, collect
                        request open). Contacting the customer now risks a
                        double payment, so Aviato waits and checks again.
    customer_dropped    the customer left, cancelled or ran out of time.
    unclear             no reason, or one we do not recognise. Only these go
                        to the language model.
"""

from __future__ import annotations

from typing import Dict

TEMPORARY = "temporary_glitch"
MISTAKE = "customer_mistake"
OTHER_METHOD = "needs_other_method"
MERCHANT = "merchant_setup"
MANDATE = "mandate_issue"
ALREADY_PAID = "already_paid"
PENDING = "still_pending"
DROPPED = "customer_dropped"
UNCLEAR = "unclear"

FIX_CATEGORIES = (
    TEMPORARY,
    MISTAKE,
    OTHER_METHOD,
    MERCHANT,
    MANDATE,
    ALREADY_PAID,
    PENDING,
    DROPPED,
    UNCLEAR,
)

#: Plain-English label for each fix category (shown in the dashboard and
#: used in the customer message templates).
FIX_LABELS: Dict[str, str] = {
    TEMPORARY: "Temporary bank/app glitch",
    MISTAKE: "Customer typed something wrong",
    OTHER_METHOD: "Needs a different payment method",
    MERCHANT: "Merchant setup problem",
    MANDATE: "Recurring mandate problem",
    ALREADY_PAID: "Already paid",
    PENDING: "Still pending",
    DROPPED: "Customer left or timed out",
    UNCLEAR: "Unclear",
}

REASONS: Dict[str, str] = {
    # ── temporary: bank, gateway, PSP or app side ──────────────────────
    "bank_technical_error": TEMPORARY,
    "gateway_technical_error": TEMPORARY,
    "issuer_technical_error": TEMPORARY,
    "bank_not_available": TEMPORARY,
    "bank_cutoff_in_progress": TEMPORARY,
    "server_error": TEMPORARY,
    "request_timed_out": TEMPORARY,
    "invalid_response_from_gateway": TEMPORARY,
    "payment_declined_due_to_high_traffic": TEMPORARY,
    "upi_app_technical_error": TEMPORARY,
    "psp_not_available": TEMPORARY,
    "psp_app_not_available": TEMPORARY,

    # ── customer typed or did something wrong; same method works ───────
    "incorrect_otp": MISTAKE,
    "otp_expired": MISTAKE,
    "otp_attempts_exceeded": MISTAKE,
    "incorrect_pin": MISTAKE,
    "incorrect_atm_pin": MISTAKE,
    "pin_attempts_exceeded": MISTAKE,
    "incorrect_cvv": MISTAKE,
    "incorrect_card_details": MISTAKE,
    "incorrect_card_expiry_date": MISTAKE,
    "incorrect_cardholder_name": MISTAKE,
    "card_number_invalid": MISTAKE,
    "authentication_failed": MISTAKE,
    "verification_failed": MISTAKE,
    "invalid_vpa": MISTAKE,
    "invalid_user_details": MISTAKE,
    "mobile_number_invalid": MISTAKE,
    # ── customer left, cancelled or ran out of time ────────────────────
    "payment_cancelled": DROPPED,
    "payment_timed_out": DROPPED,
    "payment_session_expired": DROPPED,
    "payment_collect_request_expired": DROPPED,
    # ── not failed yet: wait, do not contact ───────────────────────────
    "payment_pending": PENDING,
    "collect_request_pending": PENDING,
    "payment_pending_approval": PENDING,
    # ── this instrument cannot pay; offer another method ───────────────
    "insufficient_funds": OTHER_METHOD,
    "card_expired": OTHER_METHOD,
    "card_declined": OTHER_METHOD,
    "card_not_enrolled": OTHER_METHOD,
    "card_type_invalid": OTHER_METHOD,
    "debit_declined": OTHER_METHOD,
    "payment_declined": OTHER_METHOD,
    # Razorpay's generic failure; its own next step is "retry with a
    # different method", so this is the closest fit, not a certainty.
    "payment_failed": OTHER_METHOD,
    "authorisation_declined_by_psp": OTHER_METHOD,
    "invalid_device": OTHER_METHOD,
    "funds_blocked_by_mandate": OTHER_METHOD,
    "payment_risk_check_failed": OTHER_METHOD,
    "debit_instrument_blocked": OTHER_METHOD,
    "debit_instrument_inactive": OTHER_METHOD,
    "transaction_limit_exceeded": OTHER_METHOD,
    "transaction_daily_limit_exceeded": OTHER_METHOD,
    "transaction_daily_count_exceeded": OTHER_METHOD,
    "transaction_frequency_limit_exceeded": OTHER_METHOD,
    "transaction_on_vpa_restricted": OTHER_METHOD,
    "credit_limit_exceeded": OTHER_METHOD,
    "credit_limit_expired": OTHER_METHOD,
    "credit_limit_inactive": OTHER_METHOD,
    "credit_limit_not_approved": OTHER_METHOD,
    "credit_not_permitted": OTHER_METHOD,
    "international_transaction_not_allowed": OTHER_METHOD,
    "user_not_eligible": OTHER_METHOD,
    "user_not_registered_for_netbanking": OTHER_METHOD,
    "pin_not_set": OTHER_METHOD,
    "bank_account_invalid": OTHER_METHOD,
    "bank_account_validation_failed": OTHER_METHOD,
    "vpa_resolution_failed": OTHER_METHOD,
    "psp_app_not_supported": OTHER_METHOD,
    "psp_not_registered": OTHER_METHOD,
    "emi_plan_unavailable": OTHER_METHOD,
    "emi_greater_than_max_amount": OTHER_METHOD,
    # ── the merchant's own setup blocked it ────────────────────────────
    "payment_method_not_enabled": MERCHANT,
    "card_network_not_enabled": MERCHANT,
    "bank_not_enabled": MERCHANT,
    "merchant_not_activated": MERCHANT,
    "live_mode_not_enabled": MERCHANT,
    "recurring_payment_not_enabled": MERCHANT,
    "upi_collect_not_enabled": MERCHANT,
    "upi_intent_not_enabled": MERCHANT,
    "order_amount_mismatch": MERCHANT,
    "order_payment_method_mismatch": MERCHANT,
    "invalid_order_id": MERCHANT,
    "invalid_amount": MERCHANT,
    "invalid_currency": MERCHANT,
    "input_validation_failed": MERCHANT,
    "invalid_request": MERCHANT,
    "amount_less_than_minimum_amount": MERCHANT,
    "compliance_violation": MERCHANT,
    "collect_on_mcc_blocked": MERCHANT,
    "mcc_amount_limit_exceeded": MERCHANT,
    "payment_amount_tampered": MERCHANT,
    "mismatch_in_transaction_details": MERCHANT,
    # ── recurring mandates ─────────────────────────────────────────────
    "mandate_creation_declined": MANDATE,
    "mandate_creation_expired": MANDATE,
    "mandate_creation_failed": MANDATE,
    "mandate_creation_timeout": MANDATE,
    "reqauth_mandate_not_acknowledged": MANDATE,
    "upi_autopay_not_supported_on_psp": MANDATE,
    # ── nothing to recover ─────────────────────────────────────────────
    "order_already_paid": ALREADY_PAID,
}

#: Mandate reasons where there is no debit to retry: the mandate was never
#: set up, or is broken, so the customer has to approve (register) a new one.
#: All `mandate_creation_*` reasons are registration failures; Razorpay's next
#: step for them is "retry mandate creation", which needs the customer.
MANDATE_NEEDS_NEW_REGISTRATION = frozenset(
    {
        "mandate_creation_declined",
        "mandate_creation_expired",
        "mandate_creation_failed",
        "mandate_creation_timeout",
        "upi_autopay_not_supported_on_psp",
        "reqauth_mandate_not_acknowledged",
    }
)

#: Mandate debit failures that usually clear on their own: retry the same
#: mandate later (e.g. after payday) instead of asking for another method.
MANDATE_RETRY_LATER = frozenset(
    {
        "insufficient_funds",
        "transaction_limit_exceeded",
        "transaction_daily_limit_exceeded",
        "transaction_daily_count_exceeded",
        "transaction_frequency_limit_exceeded",
        "credit_limit_exceeded",
    }
)


def fix_for_reason(reason: str | None) -> str | None:
    """The fix category for a Razorpay reason, or None if we do not know it."""
    if not reason:
        return None
    return REASONS.get(reason.strip().lower())
