"""Step 3a of the loop — decide the intervention.

Given the diagnosis, Claude picks exactly one recovery action from a
per-class allow-list. The allow-list is enforced in code as well as described
in the prompt: if the model names anything outside it, the choice is coerced
to the most conservative allowed option and `coerced_from` records what was
attempted, so the override is visible in the audit trail rather than silent.
"""

from __future__ import annotations

from claude_client import ModelUnavailable, structured
from models import (
    ALLOWED_STRATEGIES,
    ClassificationResult,
    ClaudeStrategyChoice,
    FailureClass,
    PaymentRecord,
    RecoveryDecision,
    RecoveryStrategy,
)
from config import STOPPING_RULES

SYSTEM = """You are a senior payment recovery strategist at an Indian fintech company.

Select the single best recovery action for a failed payment, balancing:
1. RECOVERY PROBABILITY — which action is most likely to actually collect the money
2. CUSTOMER EXPERIENCE — do not spam or frustrate the customer
3. AMOUNT SENSITIVITY — high-value payments justify more effort
4. RETRY HISTORY — if it has already been retried, escalate faster; never repeat an approach that has already failed
5. COMPLIANCE — respect NPCI mandate retry windows and RBI customer-communication guidelines

STRATEGY DEFINITIONS:
- retry_same_method: Re-attempt on the same rail. Best for transient errors (gateway timeout). Avoid once retry_count >= 2.
- retry_alternate_method: Offer a different rail. Best when UPI or card has failed once — gives the customer a fresh path.
- send_payment_link: Generate a Razorpay payment link. Best for card declines — the customer picks their own method.
- send_recovery_link: Time-bound checkout recovery link. Specifically for abandoned checkouts — re-engages with minimal friction.
- retry_mandate: Re-trigger a NACH / UPI AutoPay mandate under NPCI retry rules. Only for mandate and subscription failures.
- escalate_to_merchant: Flag for manual merchant action. Use when automated recovery is unlikely to succeed but the amount justifies a human.
- write_off: Stop spending on this payment. Use when the recoverable amount is worth less than the effort to chase it.

AMOUNT TIERS:
- below ₹500: low value — prefer a cheap automated action, do not over-invest
- ₹500–₹5,000: mid value — standard recovery flow
- above ₹5,000: high value — use the most effective action; a human hand-off is justifiable

WORKED EXAMPLES:

bank_timeout, netbanking, ₹2,499, retry_count=0, allowed=[retry_same_method, send_payment_link]
-> retry_same_method
   "First-time GATEWAY_ERROR on netbanking is almost always a transient bank portal issue — a single cooldown retry resolves the majority of these without involving the customer."

upi_failure, upi, ₹999, retry_count=1, allowed=[retry_same_method, retry_alternate_method]
-> retry_alternate_method
   "UPI has already failed once, so repeating the same channel has low expected yield; offering netbanking or card gives the customer a fresh, higher-success path."

card_decline, card, ₹5,999, retry_count=0, allowed=[send_payment_link, retry_alternate_method]
-> send_payment_link
   "A card decline is a bank-side rejection that cannot be retried — a payment link lets the customer choose a different method at their own pace, maximising recovery on a high-value transaction."

checkout_abandon, upi, ₹499, retry_count=0, allowed=[send_recovery_link]
-> send_recovery_link
   "The customer dropped off voluntarily — a time-bound recovery link re-engages them in one click without restarting the whole checkout journey."

mandate_failure, nach, ₹12,000, retry_count=2, allowed=[retry_mandate, escalate_to_merchant]
-> escalate_to_merchant
   "Two mandate retries have already failed on a ₹12,000 recurring debit — further automated attempts are unlikely to succeed and the merchant needs to re-register the mandate with the customer."

unknown, upi, ₹199, retry_count=2, allowed=[escalate_to_merchant, write_off]
-> write_off
   "Unknown failure with two prior attempts on a ₹199 transaction — the cost of merchant escalation exceeds the recoverable value, so writing off is the correct economic call."

unknown, card, ₹8,500, retry_count=0, allowed=[escalate_to_merchant, write_off]
-> escalate_to_merchant
   "Unknown failure on a high-value ₹8,500 card transaction with no prior attempts — merchant review is warranted before abandoning a recoverable amount."

Choose ONLY from the allowed strategies given to you. Keep `reasoning` to one
sentence that cites the amount, the retry history and the failure type."""

_USER = """Select the recovery strategy for this payment.

Diagnosis: {failure_class} (confidence {confidence:.0%})
Diagnosis rationale: {classifier_reasoning}

Payment:
- method: {method}
- amount: ₹{amount_inr:,.2f}
- attempts already made: {retry_count} of a permitted {max_retries}

Allowed strategies: {allowed}"""


def _conservative_default(failure_class: FailureClass) -> RecoveryStrategy:
    """First entry of the allow-list — the least aggressive valid action."""
    options = ALLOWED_STRATEGIES.get(failure_class)
    return options[0] if options else RecoveryStrategy.ESCALATE


def rule_based_fallback(
    classification: ClassificationResult, payment: PaymentRecord
) -> RecoveryStrategy:
    """Deterministic strategy choice for when the model is unreachable.

    Mirrors the prompt's economics: exhausted attempts or a trivial amount
    means stop chasing; otherwise take the conservative allowed action.
    """
    options = ALLOWED_STRATEGIES.get(classification.failure_class) or [
        RecoveryStrategy.ESCALATE
    ]

    # Late in the retry sequence, prefer the hand-off option if one exists.
    if payment.retry_count >= max(1, STOPPING_RULES.max_retries - 1):
        for handoff in (RecoveryStrategy.ESCALATE, RecoveryStrategy.SEND_PAYMENT_LINK):
            if handoff in options:
                return handoff

    # A low-value unknown is not worth a human's time.
    if (
        classification.failure_class is FailureClass.UNKNOWN
        and payment.amount < 50_000  # ₹500
        and RecoveryStrategy.WRITE_OFF in options
    ):
        return RecoveryStrategy.WRITE_OFF

    return options[0]


async def select_strategy(
    classification: ClassificationResult, payment: PaymentRecord
) -> RecoveryDecision:
    """Pick the intervention. Never raises — falls back to the rule engine."""
    allowed = ALLOWED_STRATEGIES.get(classification.failure_class) or [
        RecoveryStrategy.ESCALATE
    ]
    allowed_values = [s.value for s in allowed]

    user = _USER.format(
        failure_class=classification.failure_class.value,
        confidence=classification.confidence,
        classifier_reasoning=classification.reasoning,
        method=payment.method,
        amount_inr=payment.amount_inr,
        retry_count=payment.retry_count,
        max_retries=STOPPING_RULES.max_retries,
        allowed=", ".join(allowed_values),
    )

    try:
        choice = await structured(
            system=SYSTEM,
            user=user,
            schema=ClaudeStrategyChoice,
            max_tokens=1024,
        )
    except ModelUnavailable as exc:
        strategy = rule_based_fallback(classification, payment)
        return RecoveryDecision(
            payment_id=payment.id,
            failure_class=classification.failure_class,
            strategy=strategy,
            reasoning=(
                f"Rule-based fallback — Claude was unavailable ({exc}). "
                f"Selected the conservative allowed action for "
                f"{classification.failure_class.value}."
            ),
            fallback=True,
        )

    # Enforce the allow-list in code, not just in the prompt.
    coerced_from = None
    strategy = choice.strategy
    if strategy not in allowed:
        coerced_from = strategy.value
        strategy = _conservative_default(classification.failure_class)

    return RecoveryDecision(
        payment_id=payment.id,
        failure_class=classification.failure_class,
        strategy=strategy,
        reasoning=choice.reasoning,
        coerced_from=coerced_from,
        fallback=False,
    )
