"""Step 3a of the loop: decide the intervention.

Once the diagnosis says *who has to do what* (the fix category), the action
follows from a short, fixed policy (`policy_strategy`): a temporary glitch
gets a same-method retry, a card that cannot pay gets a link to pay another
way, a merchant setup problem goes to the merchant, and so on. That policy is
deterministic, so it is testable and costs nothing.

Claude is asked only when the fix is `unclear`. It then picks exactly one
action from the failure class's allow-list. The allow-list is enforced in
code as well as in the prompt: anything outside it is coerced to the most
conservative allowed option, and `coerced_from` records what was attempted.
"""

from __future__ import annotations

from claude_client import ModelUnavailable, structured
from models import (
    ALLOWED_STRATEGIES,
    ClassificationResult,
    ClaudeStrategyChoice,
    FailureClass,
    FixCategory,
    PaymentRecord,
    RecoveryDecision,
    RecoveryStrategy,
)
from config import STOPPING_RULES
from outreach_rules import NPCI_MAX_MANDATE_RETRIES
from reason_table import MANDATE_NEEDS_NEW_REGISTRATION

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


def _pick(options: list, *preferred: RecoveryStrategy) -> RecoveryStrategy:
    """First preferred action the allow-list permits, else its first entry."""
    for strategy in preferred:
        if strategy in options:
            return strategy
    return options[0]


def policy_strategy(
    classification: ClassificationResult, payment: PaymentRecord
) -> tuple[RecoveryStrategy, str] | None:
    """The deterministic recovery policy, or None when the fix is unclear."""
    fix = classification.fix_category
    options = ALLOWED_STRATEGIES.get(classification.failure_class) or [
        RecoveryStrategy.ESCALATE
    ]
    amount = f"₹{payment.amount_inr:,.0f}"

    if fix is FixCategory.TEMPORARY:
        if payment.retry_count >= 2:
            return (
                _pick(options, RecoveryStrategy.SEND_PAYMENT_LINK, RecoveryStrategy.RETRY_ALTERNATE),
                f"A temporary glitch, but the same method has already been retried "
                f"{payment.retry_count} times, so the customer gets a link to choose "
                f"another way to pay {amount}.",
            )
        return (
            _pick(options, RecoveryStrategy.RETRY_SAME),
            f"A temporary bank or app glitch, so the same method is likely to "
            f"work on a retry for {amount}.",
        )
    if fix is FixCategory.MISTAKE:
        return (
            _pick(options, RecoveryStrategy.RETRY_SAME, RecoveryStrategy.SEND_PAYMENT_LINK),
            f"The customer entered something wrong, so they can pay {amount} with "
            f"the same method once they retry.",
        )
    if fix is FixCategory.OTHER_METHOD:
        return (
            _pick(options, RecoveryStrategy.RETRY_ALTERNATE, RecoveryStrategy.SEND_PAYMENT_LINK),
            f"This {payment.method} cannot pay, so retrying it would fail again; "
            f"the customer is offered another way to pay {amount}.",
        )
    if fix is FixCategory.MERCHANT:
        return (
            _pick(options, RecoveryStrategy.ESCALATE),
            "The merchant's own setup blocked this payment, so messaging the "
            "customer would fail again; it goes to the merchant to fix.",
        )
    if fix is FixCategory.MANDATE:
        if payment.error_reason in MANDATE_NEEDS_NEW_REGISTRATION:
            return (
                _pick(options, RecoveryStrategy.ESCALATE),
                f"The mandate was never set up or is broken ('{payment.error_reason}'), "
                f"so there is no debit to retry; the merchant asks the customer to "
                f"approve a new mandate.",
            )
        if payment.retry_count >= NPCI_MAX_MANDATE_RETRIES:
            return (
                _pick(options, RecoveryStrategy.ESCALATE),
                f"NPCI's UPI AutoPay rule allows one attempt plus "
                f"{NPCI_MAX_MANDATE_RETRIES} retries per debit (applied here to every "
                f"mandate rail), and {payment.retry_count} retries are used up; the "
                f"merchant takes it from here.",
            )
        return (
            _pick(options, RecoveryStrategy.RETRY_MANDATE),
            f"The mandate itself is fine, so the customer is asked to complete the "
            f"{amount} payment again, within NPCI's retry limits.",
        )
    if fix is FixCategory.DROPPED:
        return (
            _pick(options, RecoveryStrategy.SEND_RECOVERY_LINK, RecoveryStrategy.SEND_PAYMENT_LINK),
            f"The customer left checkout, so a time-limited link brings them back "
            f"to pay {amount} in one tap.",
        )
    if fix is FixCategory.PENDING:
        return (
            _pick(options, RecoveryStrategy.ESCALATE),
            "Razorpay says this payment may still go through (pending or awaiting "
            "approval). Contacting the customer now risks a double payment, so "
            "nobody is messaged; the merchant checks it once it settles.",
        )
    if fix is FixCategory.ALREADY_PAID:
        return (
            _pick(options, RecoveryStrategy.WRITE_OFF, RecoveryStrategy.ESCALATE),
            "Razorpay reports this order as already paid; nothing to recover.",
        )
    return None


async def select_strategy(
    classification: ClassificationResult, payment: PaymentRecord
) -> RecoveryDecision:
    """Pick the intervention. Never raises."""
    policy = policy_strategy(classification, payment)
    if policy is not None:
        strategy, reasoning = policy
        return RecoveryDecision(
            payment_id=payment.id,
            failure_class=classification.failure_class,
            strategy=strategy,
            reasoning=reasoning,
            decided_by="policy",
        )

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
            decided_by="fallback",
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
        decided_by="ai",
    )
