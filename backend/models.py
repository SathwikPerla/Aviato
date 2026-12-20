"""Pydantic models for the Aviato recovery pipeline.

Every boundary in the system — the payments coming in, the model's two
reasoning steps, the executed outcome, and the batch roll-up — is a typed
model. The two LLM calls are validated against `ClaudeClassification` and
`ClaudeStrategyChoice` by the SDK's structured-output layer, so a malformed
model response fails fast instead of poisoning the audit trail.
"""

from __future__ import annotations

from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ─────────────────────────── Taxonomies ────────────────────────────


class FailureClass(str, Enum):
    """Why a payment did not complete."""

    BANK_TIMEOUT = "bank_timeout"
    UPI_FAILURE = "upi_failure"
    CARD_DECLINE = "card_decline"
    CHECKOUT_ABANDON = "checkout_abandon"
    SUBSCRIPTION_LAPSE = "subscription_lapse"
    MANDATE_FAILURE = "mandate_failure"
    #: Netbanking payment the bank refused (not a timeout): limits, account.
    BANK_DECLINE = "bank_decline"
    #: The merchant's own Razorpay setup blocked the payment. The customer
    #: cannot fix this, so the only action is a hand-off to the merchant.
    MERCHANT_CONFIG = "merchant_config"
    UNKNOWN = "unknown"


class FixCategory(str, Enum):
    """Who has to do what before the money can arrive (see reason_table)."""

    TEMPORARY = "temporary_glitch"
    MISTAKE = "customer_mistake"
    OTHER_METHOD = "needs_other_method"
    MERCHANT = "merchant_setup"
    MANDATE = "mandate_issue"
    ALREADY_PAID = "already_paid"
    PENDING = "still_pending"
    DROPPED = "customer_dropped"
    UNCLEAR = "unclear"


class RecoveryStrategy(str, Enum):
    """What the agent does about it."""

    RETRY_SAME = "retry_same_method"
    RETRY_ALTERNATE = "retry_alternate_method"
    SEND_PAYMENT_LINK = "send_payment_link"
    SEND_RECOVERY_LINK = "send_recovery_link"
    RETRY_MANDATE = "retry_mandate"
    ESCALATE = "escalate_to_merchant"
    WRITE_OFF = "write_off"


class StoppingRule(str, Enum):
    """Which compliance limit stopped a payment, if any."""

    NONE = "none"
    MAX_RETRIES = "max_retries"
    COOLDOWN = "cooldown"
    MIN_AMOUNT = "min_amount"
    RECOVERY_WINDOW = "recovery_window"
    INVALID_RECORD = "invalid_record"
    #: Razorpay says the order is already paid, or a live lookup found a
    #: captured payment on it. Messaging the customer would ask them to pay
    #: twice.
    ALREADY_PAID = "already_paid"
    #: NPCI UPI AutoPay rule: no mandate debits 10:00-13:00 or
    #: 17:00-21:30 IST.
    NPCI_PEAK_HOURS = "npci_peak_hours"
    #: No customer messages at night (21:00-09:00 IST).
    QUIET_HOURS = "quiet_hours"
    #: Already contacted this customer in the last 24 hours.
    CONTACT_CAP = "contact_cap"


#: Strategies that represent a hand-off rather than a collection attempt.
#: Money is never counted as "in recovery" for these.
NON_COLLECTING = frozenset({RecoveryStrategy.ESCALATE, RecoveryStrategy.WRITE_OFF})

#: The action the agent is allowed to choose, per failure class. The model
#: picks from this list; anything outside it is rejected and the first
#: (most conservative) option is used instead.
ALLOWED_STRATEGIES: Dict[FailureClass, List[RecoveryStrategy]] = {
    FailureClass.BANK_TIMEOUT: [
        RecoveryStrategy.RETRY_SAME,
        RecoveryStrategy.SEND_PAYMENT_LINK,
        RecoveryStrategy.RETRY_ALTERNATE,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.UPI_FAILURE: [
        RecoveryStrategy.RETRY_SAME,
        RecoveryStrategy.RETRY_ALTERNATE,
        RecoveryStrategy.SEND_PAYMENT_LINK,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.CARD_DECLINE: [
        RecoveryStrategy.SEND_PAYMENT_LINK,
        RecoveryStrategy.RETRY_ALTERNATE,
        RecoveryStrategy.RETRY_SAME,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.BANK_DECLINE: [
        RecoveryStrategy.SEND_PAYMENT_LINK,
        RecoveryStrategy.RETRY_ALTERNATE,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.MERCHANT_CONFIG: [RecoveryStrategy.ESCALATE],
    FailureClass.CHECKOUT_ABANDON: [
        RecoveryStrategy.SEND_RECOVERY_LINK,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.SUBSCRIPTION_LAPSE: [
        RecoveryStrategy.RETRY_MANDATE,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.MANDATE_FAILURE: [
        RecoveryStrategy.RETRY_MANDATE,
        RecoveryStrategy.ESCALATE,
    ],
    FailureClass.UNKNOWN: [RecoveryStrategy.ESCALATE, RecoveryStrategy.WRITE_OFF],
}


# ───────────────────────────── Inputs ──────────────────────────────


class PaymentRecord(BaseModel):
    """One failed, abandoned or lapsed payment awaiting recovery."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128)
    order_id: str = Field(min_length=1, max_length=128)
    amount: int = Field(ge=0, le=10_000_000_00, description="Paise")
    currency: str = Field(default="INR", min_length=3, max_length=3)
    method: str = Field(min_length=1, max_length=32)
    error_code: Optional[str] = Field(default=None, max_length=64)
    error_description: Optional[str] = Field(default=None, max_length=512)
    #: Razorpay's structured error fields. `reason` is what Razorpay tells
    #: integrators to branch on; `source` says who has to act and `step` where
    #: in the flow it failed. All optional so older exports still load.
    error_reason: Optional[str] = Field(default=None, max_length=64)
    error_source: Optional[str] = Field(default=None, max_length=32)
    error_step: Optional[str] = Field(default=None, max_length=64)
    status: str = Field(min_length=1, max_length=32)
    created_at: str = Field(min_length=1, max_length=64, description="ISO-8601")
    retry_count: int = Field(default=0, ge=0, le=99)
    last_retry_at: Optional[str] = Field(default=None, max_length=64)

    # Optional contact details. Razorpay refuses to attach reminders or
    # notifications to a payment link without a contactable customer, so the
    # executor only enables them when one of these is present.
    customer_email: Optional[str] = Field(default=None, max_length=254)
    customer_contact: Optional[str] = Field(default=None, max_length=20)
    customer_name: Optional[str] = Field(default=None, max_length=80)
    #: Language for the customer message: en, hi (Hindi) or te (Telugu).
    customer_language: Optional[str] = Field(default=None, max_length=8)
    #: Issuing / netbanking bank, when Razorpay reports one. Used only for
    #: the merchant's failure-pattern report.
    bank: Optional[str] = Field(default=None, max_length=32)

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, v: str) -> str:
        return v.upper()

    @field_validator("method", "status")
    @classmethod
    def _lower_token(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("error_reason", "error_source", "error_step", "customer_language")
    @classmethod
    def _lower_optional(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        v = v.strip().lower()
        return v or None

    @property
    def amount_inr(self) -> float:
        return self.amount / 100


class CustomBatchRequest(BaseModel):
    """Body of POST /batch/stream — an operator's own payment records."""

    model_config = ConfigDict(extra="forbid")

    payments: List[PaymentRecord] = Field(min_length=1)


class ResolveEscalationRequest(BaseModel):
    """Body of POST /escalated/{id}/resolve — the merchant closing the loop."""

    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=512)


# ──────────────────── Structured model responses ────────────────────


class ClaudeClassification(BaseModel):
    """Schema Claude must fill for step 1 (diagnose).

    Only used for payments the rule table cannot diagnose.
    """

    model_config = ConfigDict(extra="forbid")

    failure_class: FailureClass
    fix_category: FixCategory
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(min_length=1, max_length=600)


class ClaudeStrategyChoice(BaseModel):
    """Schema Claude must fill for step 2 (intervene)."""

    model_config = ConfigDict(extra="forbid")

    strategy: RecoveryStrategy
    reasoning: str = Field(min_length=1, max_length=600)


# ────────────────────── Pipeline value objects ─────────────────────


class GateResult(BaseModel):
    """Outcome of the compliance gate, checked before any model call."""

    model_config = ConfigDict(extra="forbid")

    proceed: bool
    rule: StoppingRule = StoppingRule.NONE
    reason: str
    #: Set only for a cooldown block — when the payment becomes eligible.
    retry_after_minutes: Optional[int] = None


class ClassificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_id: str
    failure_class: FailureClass
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str
    fix_category: FixCategory = FixCategory.UNCLEAR
    #: "rules" (Razorpay reason table), "ai" (Claude, for unclear cases) or
    #: "fallback" (Claude was needed but unreachable).
    diagnosed_by: str = "rules"
    #: True when the model was unreachable and the deterministic rule-based
    #: fallback classified this payment instead.
    fallback: bool = False


class RecoveryDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_id: str
    failure_class: FailureClass
    strategy: RecoveryStrategy
    reasoning: str
    #: Set when the model proposed a strategy outside the allow-list and was
    #: overridden — visible in the audit trail.
    coerced_from: Optional[str] = None
    fallback: bool = False
    #: "policy" (deterministic), "ai" (Claude, unclear cases only) or
    #: "fallback".
    decided_by: str = "policy"


class RecoveryOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_id: str
    strategy: RecoveryStrategy
    success: bool
    amount: int = Field(ge=0, description="Paise placed into recovery")
    details: str
    razorpay_entity_id: Optional[str] = None
    #: Secondary id — payment links resolve to an order at capture time, so
    #: both are stored to make webhook reconciliation possible.
    razorpay_reference_id: Optional[str] = None
    short_url: Optional[str] = None
    simulated: bool = False


class ClassStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int = 0
    initiated: int = 0
    confirmed: int = 0


class BatchSummary(BaseModel):
    """Roll-up returned by POST /batch/run and the SSE `done` event."""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    execution_mode: str
    total: int
    eligible: int
    initiated: int
    confirmed: int
    failed: int
    skipped: int
    #: Passed the gate but deliberately not contacted (control group).
    held_out: int = 0
    #: How each payment was diagnosed: rules / ai / fallback.
    diagnosed_by: Dict[str, int] = Field(default_factory=dict)
    total_amount_initiated: int
    recovery_rate: float
    by_failure_class: Dict[str, ClassStats] = Field(default_factory=dict)
    by_strategy: Dict[str, ClassStats] = Field(default_factory=dict)
    exceptions: List[str] = Field(default_factory=list)
    started_at: str
    finished_at: str
