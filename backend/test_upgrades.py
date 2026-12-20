"""Tests for the recovery upgrades: rules-first diagnosis, the recovery
policy, NPCI / quiet-hours / contact rules, the holdout group, customer
messages and the merchant report.

Offline and deterministic like `test_aviato.py`: no API key, no email, no
network. Model calls are replaced with fakes.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("AVIATO_EXECUTION_MODE", "simulation")
os.environ.setdefault("AVIATO_SCHEDULER_ENABLED", "false")
os.environ["AVIATO_QUIET_HOURS"] = "off"
for _var in ("SMTP_USER", "SMTP_APP_PASSWORD", "TEST_CUSTOMER_EMAIL"):
    os.environ[_var] = ""
os.environ["AVIATO_AI_MESSAGES"] = "false"

import config  # noqa: E402
import database  # noqa: E402
import claude_client  # noqa: E402
import holdout  # noqa: E402
import insights  # noqa: E402
import messaging  # noqa: E402
import outreach_rules  # noqa: E402
from batch_generator import generate_batch  # noqa: E402
from classifier import classify_payment, diagnose_by_rules  # noqa: E402
from models import (  # noqa: E402
    ALLOWED_STRATEGIES,
    ClassificationResult,
    ClaudeClassification,
    FailureClass,
    FixCategory,
    PaymentRecord,
    RecoveryStrategy,
    StoppingRule,
)
from reason_table import FIX_CATEGORIES, REASONS, fix_for_reason  # noqa: E402
from reconcile import confirm, extract_capture, settle_simulated  # noqa: E402
from stopping_rules import check_stopping_rules  # noqa: E402
from strategy import policy_strategy, select_strategy  # noqa: E402

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def _recent() -> str:
    """An hour ago: inside the recovery window whenever the tests run."""
    return (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


def payment(**overrides) -> PaymentRecord:
    base = dict(
        id="pay_up_0001",
        order_id="order_up_0001",
        amount=99_900,
        method="card",
        error_code="BAD_REQUEST_ERROR",
        error_description="declined",
        status="failed",
        created_at="2026-06-01T10:00:00+00:00",
    )
    base.update(overrides)
    return PaymentRecord(**base)


def ist(hour: int, minute: int = 0) -> datetime:
    """A UTC datetime that is `hour:minute` in India."""
    total = hour * 60 + minute - 330
    total %= 24 * 60
    return datetime(2026, 6, 1, total // 60, total % 60, tzinfo=timezone.utc)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "u.db"))
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "u.db"), raising=False)
    monkeypatch.setattr(database, "_conn", None)
    # A fresh lock per test: an asyncio lock is bound to one event loop.
    monkeypatch.setattr(database, "_write_lock", asyncio.Lock())
    await database.init_db()
    yield
    await database.close_db()


def _model_must_not_be_called(monkeypatch):
    async def boom(**_kwargs):
        raise AssertionError("the model was called for a payment the rules can read")

    monkeypatch.setattr("classifier.structured", boom)
    monkeypatch.setattr("strategy.structured", boom)


def _model_offline(monkeypatch):
    async def unavailable(**_kwargs):
        raise claude_client.ModelUnavailable("offline for this test")

    for target in ("classifier.structured", "strategy.structured", "messaging.structured", "insights.structured"):
        monkeypatch.setattr(target, unavailable)


# ═══════════════════════════ Reason table ════════════════════════════


class TestReasonTable:
    def test_every_reason_maps_to_a_known_fix(self):
        assert REASONS
        for reason, fix in REASONS.items():
            assert reason == reason.lower().strip()
            assert fix in FIX_CATEGORIES
            FixCategory(fix)  # also a valid enum value

    def test_lookup_is_case_insensitive_and_unknown_is_none(self):
        assert fix_for_reason("Insufficient_Funds") == "needs_other_method"
        assert fix_for_reason("a_reason_razorpay_added_tomorrow") is None
        assert fix_for_reason(None) is None


# ═════════════════════════ Rules-first diagnosis ═════════════════════


class TestDiagnosis:
    @pytest.mark.parametrize(
        "kwargs,failure_class,fix",
        [
            (dict(method="card", error_reason="insufficient_funds"), FailureClass.CARD_DECLINE, FixCategory.OTHER_METHOD),
            (dict(method="card", error_reason="incorrect_otp"), FailureClass.CARD_DECLINE, FixCategory.MISTAKE),
            (dict(method="card", error_reason="issuer_technical_error"), FailureClass.BANK_TIMEOUT, FixCategory.TEMPORARY),
            (dict(method="netbanking", error_reason="bank_technical_error"), FailureClass.BANK_TIMEOUT, FixCategory.TEMPORARY),
            (dict(method="netbanking", error_reason="user_not_registered_for_netbanking"), FailureClass.BANK_DECLINE, FixCategory.OTHER_METHOD),
            (dict(method="upi", error_reason="incorrect_pin"), FailureClass.UPI_FAILURE, FixCategory.MISTAKE),
            (dict(method="card", error_reason="payment_method_not_enabled"), FailureClass.MERCHANT_CONFIG, FixCategory.MERCHANT),
            (dict(method="nach", error_reason="insufficient_funds"), FailureClass.MANDATE_FAILURE, FixCategory.MANDATE),
            (dict(method="upi", error_reason="payment_timed_out"), FailureClass.CHECKOUT_ABANDON, FixCategory.DROPPED),
            (dict(method="upi", error_reason="payment_pending"), FailureClass.UPI_FAILURE, FixCategory.PENDING),
            (dict(method="emandate", error_reason="mandate_creation_declined"), FailureClass.MANDATE_FAILURE, FixCategory.MANDATE),
            (dict(status="created", error_code=None, error_description=None), FailureClass.CHECKOUT_ABANDON, FixCategory.DROPPED),
            (dict(method="netbanking", error_code="GATEWAY_ERROR"), FailureClass.BANK_TIMEOUT, FixCategory.TEMPORARY),
        ],
    )
    def test_rules_read_razorpay_reasons(self, kwargs, failure_class, fix):
        result = diagnose_by_rules(payment(**kwargs))
        assert result is not None
        assert result.failure_class is failure_class
        assert result.fix_category is fix
        assert result.diagnosed_by == "rules"

    def test_description_only_records_are_left_to_the_model(self):
        assert diagnose_by_rules(payment(method="upi", error_description="account frozen")) is None
        assert diagnose_by_rules(payment(error_reason="brand_new_reason")) is None

    @pytest.mark.anyio
    async def test_rules_never_call_the_model(self, monkeypatch):
        _model_must_not_be_called(monkeypatch)
        result = await classify_payment(payment(error_reason="card_expired"))
        assert result.diagnosed_by == "rules"

    @pytest.mark.anyio
    async def test_unclear_payment_uses_the_model(self, monkeypatch):
        async def fake(**kwargs):
            assert kwargs["schema"] is ClaudeClassification
            return ClaudeClassification(
                failure_class=FailureClass.CARD_DECLINE,
                fix_category=FixCategory.MISTAKE,
                confidence=0.8,
                reasoning="CVV mismatch means the customer can retry the same card.",
            )

        monkeypatch.setattr("classifier.structured", fake)
        result = await classify_payment(payment(error_description="CVV mismatch"))
        assert result.diagnosed_by == "ai"
        assert result.fix_category is FixCategory.MISTAKE

    @pytest.mark.anyio
    async def test_model_may_not_declare_a_payment_already_paid(self, monkeypatch):
        async def fake(**_kwargs):
            return ClaudeClassification(
                failure_class=FailureClass.UNKNOWN,
                fix_category=FixCategory.ALREADY_PAID,
                confidence=0.9,
                reasoning="looks paid",
            )

        monkeypatch.setattr("classifier.structured", fake)
        result = await classify_payment(payment(error_description="??"))
        assert result.fix_category is FixCategory.UNCLEAR

    @pytest.mark.anyio
    async def test_model_offline_falls_back_and_says_so(self, monkeypatch):
        _model_offline(monkeypatch)
        result = await classify_payment(payment(error_description="something odd"))
        assert result.diagnosed_by == "fallback"
        assert result.fix_category is FixCategory.UNCLEAR
        assert result.fallback is True

    def test_most_of_a_synthetic_batch_needs_no_model(self):
        batch = generate_batch(300, seed=11)
        unread = [p for p in batch if diagnose_by_rules(p) is None]
        assert 0 < len(unread) < len(batch) * 0.3


# ═════════════════════════ Recovery policy ═══════════════════════════


def _classified(failure_class, fix, **kw):
    return ClassificationResult(
        payment_id="pay_up_0001",
        failure_class=failure_class,
        fix_category=fix,
        confidence=0.9,
        reasoning="test",
        **kw,
    )


class TestPolicy:
    @pytest.mark.parametrize(
        "failure_class,fix,expected",
        [
            (FailureClass.BANK_TIMEOUT, FixCategory.TEMPORARY, RecoveryStrategy.RETRY_SAME),
            (FailureClass.UPI_FAILURE, FixCategory.MISTAKE, RecoveryStrategy.RETRY_SAME),
            (FailureClass.CARD_DECLINE, FixCategory.OTHER_METHOD, RecoveryStrategy.RETRY_ALTERNATE),
            (FailureClass.BANK_DECLINE, FixCategory.OTHER_METHOD, RecoveryStrategy.RETRY_ALTERNATE),
            (FailureClass.MERCHANT_CONFIG, FixCategory.MERCHANT, RecoveryStrategy.ESCALATE),
            (FailureClass.CHECKOUT_ABANDON, FixCategory.DROPPED, RecoveryStrategy.SEND_RECOVERY_LINK),
            (FailureClass.MANDATE_FAILURE, FixCategory.MANDATE, RecoveryStrategy.RETRY_MANDATE),
        ],
    )
    def test_policy_choices(self, failure_class, fix, expected):
        strategy, reasoning = policy_strategy(_classified(failure_class, fix), payment())
        assert strategy is expected
        assert strategy in ALLOWED_STRATEGIES[failure_class]
        assert reasoning

    @pytest.mark.parametrize("failure_class", list(FailureClass))
    @pytest.mark.parametrize("fix", [f for f in FixCategory if f is not FixCategory.UNCLEAR])
    def test_policy_always_stays_inside_the_allow_list(self, failure_class, fix):
        strategy, _ = policy_strategy(_classified(failure_class, fix), payment(retry_count=2))
        assert strategy in ALLOWED_STRATEGIES[failure_class]

    def test_unclear_is_not_decided_by_policy(self):
        assert policy_strategy(_classified(FailureClass.UNKNOWN, FixCategory.UNCLEAR), payment()) is None

    def test_repeated_glitch_moves_to_a_link(self):
        strategy, _ = policy_strategy(
            _classified(FailureClass.BANK_TIMEOUT, FixCategory.TEMPORARY), payment(retry_count=2)
        )
        assert strategy is RecoveryStrategy.SEND_PAYMENT_LINK

    def test_broken_mandate_is_never_retried(self):
        strategy, _ = policy_strategy(
            _classified(FailureClass.MANDATE_FAILURE, FixCategory.MANDATE),
            payment(method="emandate", error_reason="mandate_creation_declined"),
        )
        assert strategy is RecoveryStrategy.ESCALATE

    def test_npci_retry_limit_hands_off(self):
        strategy, reasoning = policy_strategy(
            _classified(FailureClass.MANDATE_FAILURE, FixCategory.MANDATE),
            payment(method="nach", retry_count=outreach_rules.NPCI_MAX_MANDATE_RETRIES),
        )
        assert strategy is RecoveryStrategy.ESCALATE
        assert "NPCI" in reasoning

    @pytest.mark.anyio
    async def test_policy_decisions_never_call_the_model(self, monkeypatch):
        _model_must_not_be_called(monkeypatch)
        decision = await select_strategy(
            _classified(FailureClass.CARD_DECLINE, FixCategory.OTHER_METHOD), payment()
        )
        assert decision.decided_by == "policy"


# ═════════════════════ Already paid, NPCI, quiet hours ════════════════


class TestTimingAndContactRules:
    def test_already_paid_is_blocked_at_the_gate(self):
        gate = check_stopping_rules(payment(error_reason="order_already_paid"), now=NOW)
        assert not gate.proceed and gate.rule is StoppingRule.ALREADY_PAID

    def test_npci_peak_hours_defer_mandate_debits(self):
        gate = outreach_rules.check_outreach(RecoveryStrategy.RETRY_MANDATE, payment(), now=ist(11, 0))
        assert gate.rule is StoppingRule.NPCI_PEAK_HOURS
        assert gate.retry_after_minutes == 120  # until 13:00 IST

    def test_npci_evening_window_ends_at_half_past_nine(self):
        assert outreach_rules.minutes_until_npci_window_ends(ist(21, 0)) == 30
        assert outreach_rules.minutes_until_npci_window_ends(ist(14, 0)) == 0

    def test_mandate_debit_allowed_off_peak(self):
        gate = outreach_rules.check_outreach(RecoveryStrategy.RETRY_MANDATE, payment(), now=ist(14, 0))
        assert gate.proceed

    def test_quiet_hours_defer_messages_overnight(self, monkeypatch):
        monkeypatch.setenv("AVIATO_QUIET_HOURS", "21-9")
        gate = outreach_rules.check_outreach(RecoveryStrategy.SEND_PAYMENT_LINK, payment(), now=ist(22, 0))
        assert gate.rule is StoppingRule.QUIET_HOURS
        assert gate.retry_after_minutes == 11 * 60  # until 09:00 IST
        early = outreach_rules.check_outreach(RecoveryStrategy.SEND_PAYMENT_LINK, payment(), now=ist(8, 30))
        assert early.retry_after_minutes == 30

    def test_quiet_hours_can_be_switched_off(self, monkeypatch):
        monkeypatch.setenv("AVIATO_QUIET_HOURS", "off")
        assert outreach_rules.check_outreach(
            RecoveryStrategy.SEND_PAYMENT_LINK, payment(), now=ist(23, 0)
        ).proceed

    def test_hand_offs_are_not_messages(self, monkeypatch):
        monkeypatch.setenv("AVIATO_QUIET_HOURS", "21-9")
        assert outreach_rules.check_outreach(RecoveryStrategy.ESCALATE, payment(), now=ist(23, 0)).proceed

    def test_contact_cap(self):
        gate = outreach_rules.check_outreach(
            RecoveryStrategy.SEND_PAYMENT_LINK, payment(), contacted_recently=True, now=ist(12, 0)
        )
        assert gate.rule is StoppingRule.CONTACT_CAP

    def test_contact_key_normalises(self):
        assert outreach_rules.contact_key(payment(customer_email=" A@B.com ")) == "email:a@b.com"
        assert outreach_rules.contact_key(payment(customer_contact="+91 98450 12345")) == "phone:9845012345"
        assert outreach_rules.contact_key(payment()) is None


# ═══════════════════════════ Holdout group ═══════════════════════════


class TestHoldout:
    def test_assignment_is_stable(self):
        assert all(holdout.assign_cohort(f"pay_{i}", 20) == holdout.assign_cohort(f"pay_{i}", 20) for i in range(200))

    def test_split_matches_the_percentage(self):
        held = sum(holdout.assign_cohort(f"pay_{i}", 20) == "holdout" for i in range(5000))
        assert 900 <= held <= 1100

    def test_zero_percent_holds_out_nobody(self):
        assert all(holdout.assign_cohort(f"pay_{i}", 0) == "treated" for i in range(500))

    def test_small_groups_give_no_verdict(self):
        rows = [{"cohort": "treated", "confirmed": 1, "original_amount": 100}] * 10 + [
            {"cohort": "holdout", "confirmed": 0, "original_amount": 100}
        ] * 3
        report = holdout.lift_report(rows)
        assert report["verdict"] == "not_enough_data"
        assert report["incremental_amount"] == 0

    def test_clear_lift_is_reported_with_an_interval(self):
        rows = (
            [{"cohort": "treated", "confirmed": 1, "original_amount": 1000}] * 60
            + [{"cohort": "treated", "confirmed": 0, "original_amount": 1000}] * 40
            + [{"cohort": "holdout", "confirmed": 1, "original_amount": 1000}] * 10
            + [{"cohort": "holdout", "confirmed": 0, "original_amount": 1000}] * 40
        )
        report = holdout.lift_report(rows)
        assert report["verdict"] == "helped"
        assert report["lift"] == pytest.approx(0.6 - 0.2)
        low, high = report["interval_95"]
        assert 0 < low < 0.4 < high
        assert report["incremental_amount"] == int(round(0.4 * 100 * 1000))

    def test_no_difference_is_not_called_a_win(self):
        rows = (
            [{"cohort": "treated", "confirmed": i % 2, "original_amount": 1000} for i in range(40)]
            + [{"cohort": "holdout", "confirmed": i % 2, "original_amount": 1000} for i in range(40)]
        )
        assert holdout.lift_report(rows)["verdict"] == "no_clear_difference"


# ═══════════════════════════ Customer messages ═══════════════════════


class TestMessages:
    @pytest.mark.parametrize(
        "subject,body",
        [
            ("Pay now", "Click https://evil.example to pay"),
            ("Pay now", "Visit rzp.io/abc"),
            ("Pay now", "Your ₹499 is pending"),
            ("Pay now", "Rs 499 pending"),
            ("Pay now", "Order 49900 failed"),
            ("Pay now", "Email us at help@shop.in"),
        ],
    )
    def test_unsafe_drafts_are_rejected(self, subject, body):
        assert not messaging.copy_is_safe(subject, body)

    def test_plain_draft_is_safe(self):
        assert messaging.copy_is_safe("Your payment did not go through", "Your bank had a short problem. Please try again.")

    def test_link_and_amount_come_from_code(self):
        p = payment(customer_name="Ramesh Kumar", customer_language="te", amount=49_900)
        copy = {"language": "te", "subject": "s", "body": "BODY", "written_by": "template"}
        text = messaging.render(p, copy, "https://rzp.io/i/abc")
        assert "Ramesh" in text and "BODY" in text
        assert "₹499.00" in text and "https://rzp.io/i/abc" in text

    def test_templates_exist_for_every_language_and_fix(self):
        for lang in messaging.LANGUAGES:
            p = payment(customer_language=lang)
            for fix in ("temporary_glitch", "customer_mistake", "needs_other_method", "customer_dropped", "mandate_issue", "unclear"):
                subject, body = messaging.template_copy(p, fix, RecoveryStrategy.RETRY_SAME)
                assert subject and body

    def test_unknown_language_falls_back_to_english(self):
        assert messaging.language_for(payment(customer_language="fr")) == "en"

    @pytest.mark.anyio
    async def test_unsafe_ai_draft_falls_back_to_template(self, monkeypatch):
        monkeypatch.setenv("AVIATO_AI_MESSAGES", "true")
        monkeypatch.setattr(messaging, "is_configured", lambda: True)

        async def fake(**_kwargs):
            return messaging.MessageCopy(subject="Pay ₹499 now", body="Go to https://x.example")

        monkeypatch.setattr("messaging.structured", fake)
        copy = await messaging.compose(
            payment(), _classified(FailureClass.CARD_DECLINE, FixCategory.OTHER_METHOD), RecoveryStrategy.RETRY_ALTERNATE
        )
        assert copy["written_by"].startswith("template")

    @pytest.mark.anyio
    async def test_safe_ai_draft_is_used(self, monkeypatch):
        monkeypatch.setenv("AVIATO_AI_MESSAGES", "true")
        monkeypatch.setattr(messaging, "is_configured", lambda: True)

        async def fake(**_kwargs):
            return messaging.MessageCopy(subject="Your payment did not go through", body="Your card could not pay. Please try another way.")

        monkeypatch.setattr("messaging.structured", fake)
        copy = await messaging.compose(
            payment(), _classified(FailureClass.CARD_DECLINE, FixCategory.OTHER_METHOD), RecoveryStrategy.RETRY_ALTERNATE
        )
        assert copy["written_by"] == "ai"

    @pytest.mark.anyio
    async def test_unconfigured_email_is_a_dry_run_in_the_outbox(self, db):
        copy = {"language": "en", "subject": "s", "body": "b", "written_by": "template"}
        result = await messaging.deliver(
            batch_id="b1", payment=payment(), copy=copy, link_url="https://rzp.io/i/x",
            contact_key="email:a@b.com", allow_send=True,
        )
        assert result["status"] == "dry_run"
        rows = await database.fetch_all("SELECT * FROM messages")
        assert len(rows) == 1 and rows[0]["status"] == "dry_run"
        assert await messaging.contacted_recently("email:a@b.com")
        assert not await messaging.contacted_recently("email:other@b.com")

    @pytest.mark.anyio
    async def test_email_only_ever_goes_to_the_test_inbox(self, db, monkeypatch):
        monkeypatch.setenv("SMTP_USER", "me@gmail.com")
        monkeypatch.setenv("SMTP_APP_PASSWORD", "abcd efgh ijkl mnop")
        monkeypatch.setenv("TEST_CUSTOMER_EMAIL", "inbox@gmail.com")
        sent = []
        monkeypatch.setattr(messaging, "_send_sync", lambda settings, subject, text: sent.append(settings["to"]))
        copy = {"language": "en", "subject": "s", "body": "b", "written_by": "template"}
        result = await messaging.deliver(
            batch_id="b1", payment=payment(customer_email="stranger@example.com"), copy=copy,
            link_url=None, contact_key=None, allow_send=True,
        )
        assert result["status"] == "sent"
        assert sent == ["inbox@gmail.com"]


# ═════════════════════ Holdout reconciliation & money ═════════════════


async def _insert_row(**kw):
    base = dict(
        batch_id="b1", payment_id="pay_h1", failure_class="card_decline", strategy="holdout",
        recovered=0, confirmed=0, settlement_status="pending", amount=0, original_amount=50_000,
        confirmed_amount=0, retry_count=0, simulated=0, resolved=0, timestamp="2026-06-01T10:00:00+00:00",
        cohort="holdout", original_order_id="order_h1", fix_category="temporary_glitch",
    )
    base.update(kw)
    cols = ", ".join(base)
    marks = ", ".join("?" for _ in base)
    async with database.write() as conn:
        await conn.execute(f"INSERT INTO recovery_results ({cols}) VALUES ({marks})", tuple(base.values()))


@pytest.mark.anyio
async def test_held_out_customer_paying_on_their_own_is_confirmed(db):
    await _insert_row()
    capture = extract_capture(
        "payment.captured",
        {"payload": {"payment": {"entity": {"order_id": "order_h1", "amount": 50_000}}}},
    )
    row = await confirm(**capture, source="webhook:payment.captured")
    assert row and row["cohort"] == "holdout" and row["confirmed_amount"] == 50_000


def test_authorized_is_not_captured_money():
    body = {"payload": {"payment": {"entity": {"order_id": "order_1", "amount": 100}}}}
    assert extract_capture("payment.authorized", body) is None


@pytest.mark.anyio
async def test_simulated_settlement_covers_the_holdout(db):
    for i in range(40):
        await _insert_row(payment_id=f"pay_h{i}", original_order_id=f"order_h{i}", simulated=1)
    await settle_simulated(limit=500)
    rows = await database.fetch_all("SELECT settlement_status FROM recovery_results")
    assert all(r["settlement_status"] in ("confirmed", "lapsed") for r in rows)
    assert any(r["settlement_status"] == "confirmed" for r in rows)


@pytest.mark.anyio
async def test_holdout_money_is_never_counted_as_recovered(db, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    import main

    await _insert_row(confirmed=1, confirmed_amount=50_000, settlement_status="confirmed")
    await _insert_row(
        payment_id="pay_t1", strategy="send_payment_link", cohort="treated", recovered=1,
        amount=70_000, original_amount=70_000, confirmed=1, confirmed_amount=70_000,
        settlement_status="confirmed", original_order_id="order_t1",
    )
    async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://t") as client:
        overview = (await client.get("/analytics/overview")).json()
        lift = (await client.get("/analytics/lift")).json()
    assert overview["amount_confirmed"] == 70_000
    assert overview["held_out"] == 1
    assert lift["treated"]["n"] == 1 and lift["holdout"]["n"] == 1
    assert lift["verdict"] == "not_enough_data"


# ═══════════════════════ The full loop, end to end ═══════════════════


@pytest.mark.anyio
async def test_batch_with_quiet_hours_defers_messages_not_handoffs(db, monkeypatch):
    _model_offline(monkeypatch)
    monkeypatch.setenv("AVIATO_QUIET_HOURS", "0-23")  # always quiet for this test
    monkeypatch.setenv("AVIATO_HOLDOUT_PERCENT", "0")
    from batch_runner import run_batch

    batch = [
        payment(id="pay_q1", order_id="order_q1", error_reason="insufficient_funds", created_at=_recent()),
        payment(id="pay_q2", order_id="order_q2", error_reason="payment_method_not_enabled", created_at=_recent()),
    ]
    summary = await run_batch(batch, source="test")
    rows = {r["payment_id"]: r for r in await database.fetch_all("SELECT * FROM recovery_results")}
    assert rows["pay_q1"]["block_rule"] == "quiet_hours"
    assert rows["pay_q2"]["strategy"] == "escalate_to_merchant"
    queued = await database.fetch_all("SELECT payment_id FROM scheduled_retries WHERE status='pending'")
    assert [q["payment_id"] for q in queued] == ["pay_q1"]
    assert summary.skipped == 1


@pytest.mark.anyio
async def test_batch_messages_only_treated_customers_and_caps_real_sends(db, monkeypatch):
    _model_offline(monkeypatch)
    monkeypatch.setenv("AVIATO_HOLDOUT_PERCENT", "30")
    monkeypatch.setenv("SMTP_USER", "me@gmail.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "abcdefghijklmnop")
    monkeypatch.setenv("TEST_CUSTOMER_EMAIL", "inbox@gmail.com")
    monkeypatch.setenv("AVIATO_EMAIL_MAX_PER_BATCH", "2")
    sent = []
    monkeypatch.setattr(messaging, "_send_sync", lambda settings, subject, text: sent.append(subject))
    from batch_runner import run_batch

    batch = [
        payment(
            id=f"pay_m{i}", order_id=f"order_m{i}", error_reason="bank_technical_error",
            method="netbanking", created_at=_recent(),
        )
        for i in range(20)
    ]
    summary = await run_batch(batch, source="test")
    assert summary.held_out > 0
    assert summary.diagnosed_by == {"rules": 20}

    messages = await database.fetch_all("SELECT payment_id, status FROM messages")
    held = {
        r["payment_id"]
        for r in await database.fetch_all("SELECT payment_id FROM recovery_results WHERE cohort='holdout'")
    }
    assert held and not held & {m["payment_id"] for m in messages}
    assert len(sent) == 2
    assert sum(m["status"] == "sent" for m in messages) == 2
    assert sum(m["status"] == "dry_run" for m in messages) == len(messages) - 2


@pytest.mark.anyio
async def test_ingest_carries_aviatos_own_retry_history(db, monkeypatch):
    import razorpay_ingest

    await _insert_row(
        payment_id="pay_seen", strategy="send_payment_link", cohort="treated", recovered=1,
        timestamp="2026-06-01T09:00:00+00:00",
    )
    records = await razorpay_ingest.with_retry_history([payment(id="pay_seen"), payment(id="pay_new")])
    by_id = {r.id: r for r in records}
    assert by_id["pay_seen"].retry_count == 1
    assert by_id["pay_seen"].last_retry_at == "2026-06-01T09:00:00+00:00"
    assert by_id["pay_new"].retry_count == 0


# ═══════════════════════════ Merchant report ═════════════════════════


def test_note_may_not_invent_numbers():
    facts = {"payments": 12, "at_stake_rupees": 4500, "days": 7}
    good = insights.MerchantNote(headline="12 failed payments worth ₹4,500 in 7 days.", points=["Most were bank glitches."], actions=[])
    bad = insights.MerchantNote(headline="12 failed payments, 35% were bank glitches.", points=["x"], actions=[])
    assert insights.note_numbers_are_facts(good, facts)
    assert not insights.note_numbers_are_facts(bad, facts)


@pytest.mark.anyio
async def test_report_flags_a_bank_and_merchant_fixable_failures(db):
    from audit import utc_now

    for i in range(6):
        await _insert_row(
            payment_id=f"pay_s{i}", strategy="retry_same_method", cohort="treated",
            fix_category="temporary_glitch", bank="SBI", error_reason="bank_technical_error", timestamp=utc_now(),
        )
    await _insert_row(
        payment_id="pay_h9", strategy="retry_same_method", cohort="treated",
        fix_category="temporary_glitch", bank="HDFC", error_reason="bank_technical_error", timestamp=utc_now(),
    )
    await _insert_row(
        payment_id="pay_m9", strategy="escalate_to_merchant", cohort="treated",
        fix_category="merchant_setup", error_reason="payment_method_not_enabled", timestamp=utc_now(),
    )
    facts = await insights.build_facts(7)
    assert facts["payments"] == 8
    assert facts["flagged_bank"]["bank"] == "SBI"
    assert facts["merchant_fixable"][0]["reason"] == "payment_method_not_enabled"
    note = insights.template_note(facts)
    assert note["actions"] and "SBI" in " ".join(note["points"])


class TestReviewFixes:
    """Findings from the payments-domain review."""

    def test_mandate_short_of_funds_is_retried_not_switched(self):
        p = payment(method="nach", error_reason="insufficient_funds")
        c = diagnose_by_rules(p)
        strategy, why = policy_strategy(c, p)
        assert strategy is RecoveryStrategy.RETRY_MANDATE
        assert "cannot pay" not in why

    def test_mandate_registration_failure_is_never_retried(self):
        for method in ("upi", "emandate", "nach"):
            p = payment(method=method, error_reason="mandate_creation_timeout")
            c = diagnose_by_rules(p)
            strategy, why = policy_strategy(c, p)
            assert strategy is RecoveryStrategy.ESCALATE, method
            assert "new mandate" in why

    def test_pending_payment_is_not_contacted(self):
        for reason in ("payment_pending", "collect_request_pending", "payment_pending_approval"):
            p = payment(method="upi", error_reason=reason)
            c = diagnose_by_rules(p)
            assert c.fix_category is FixCategory.PENDING
            strategy, _ = policy_strategy(c, p)
            assert strategy is RecoveryStrategy.ESCALATE


def test_newcombe_interval_matches_the_published_example():
    # Newcombe (1998), Stat Med 17:873, example (a): 56/70 vs 48/80.
    low, high = holdout.newcombe_interval(56, 70, 48, 80)
    assert round(low, 4) == 0.0524 and round(high, 4) == 0.3339


@pytest.mark.anyio
async def test_holdout_is_filtered_exactly_like_treated(db, monkeypatch):
    """Quiet hours defer held-out payments too, and hand-offs stay out of the
    experiment, so the two groups are compared like-for-like."""
    _model_offline(monkeypatch)
    monkeypatch.setenv("AVIATO_QUIET_HOURS", "0-23")
    monkeypatch.setenv("AVIATO_HOLDOUT_PERCENT", "50")
    from batch_runner import run_batch

    batch = [
        payment(id=f"pay_s{i}", order_id=f"order_s{i}", error_reason="insufficient_funds", created_at=_recent())
        for i in range(12)
    ] + [
        payment(id="pay_merch", order_id="order_merch", error_reason="payment_method_not_enabled", created_at=_recent())
    ]
    summary = await run_batch(batch, source="test")
    rows = {r["payment_id"]: r for r in await database.fetch_all("SELECT * FROM recovery_results")}
    assert summary.held_out == 0
    assert all(rows[f"pay_s{i}"]["block_rule"] == "quiet_hours" for i in range(12))
    assert rows["pay_merch"]["cohort"] is None


@pytest.mark.anyio
async def test_paying_the_original_order_cancels_the_open_link(db, monkeypatch):
    import reconcile

    calls = []

    async def fake_cancel(link_id):
        calls.append(link_id)
        return "cancelled"

    monkeypatch.setattr(reconcile, "cancel_payment_link", fake_cancel)
    await _insert_row(
        payment_id="pay_dbl", strategy="send_payment_link", cohort="treated", recovered=1,
        razorpay_entity_id="plink_live123", original_order_id="order_orig1",
    )
    row = await confirm(entity_id="order_orig1", captured_amount=50000)
    assert row is not None and calls == ["plink_live123"]
    actions = await database.fetch_all("SELECT outcome FROM audit_log WHERE action='link_cancelled'")
    assert [a["outcome"] for a in actions] == ["cancelled"]

    # Paying through the link itself cancels nothing.
    calls.clear()
    await _insert_row(
        payment_id="pay_link", strategy="send_payment_link", cohort="treated", recovered=1,
        razorpay_entity_id="plink_live456", original_order_id="order_orig2",
    )
    await confirm(entity_id="plink_live456", captured_amount=50000)
    assert calls == []


@pytest.mark.anyio
async def test_deferred_payment_actually_runs_when_its_time_comes(db, monkeypatch):
    """Regression: the scheduler used to stamp last_retry_at=now before the
    re-run, so the cooldown rule blocked it and the deferral was dropped."""
    _model_offline(monkeypatch)
    monkeypatch.setenv("AVIATO_HOLDOUT_PERCENT", "0")
    monkeypatch.setenv("AVIATO_QUIET_HOURS", "0-23")
    from batch_runner import run_batch
    from retry_scheduler import process_due_retries

    p = payment(id="pay_night", order_id="order_night", error_reason="insufficient_funds", created_at=_recent())
    await run_batch([p], source="test")
    async with database.write() as conn:
        await conn.execute("UPDATE scheduled_retries SET scheduled_for = '2000-01-01T00:00:00+00:00'")

    monkeypatch.setenv("AVIATO_QUIET_HOURS", "off")
    assert await process_due_retries() == 1
    rows = await database.fetch_all(
        "SELECT recovered, block_rule FROM recovery_results WHERE payment_id='pay_night' ORDER BY id"
    )
    assert rows[0]["block_rule"] == "quiet_hours"
    assert rows[-1]["recovered"] == 1 and rows[-1]["block_rule"] is None


@pytest.mark.anyio
async def test_one_customer_gets_one_message_per_batch(db, monkeypatch):
    _model_offline(monkeypatch)
    monkeypatch.setenv("AVIATO_HOLDOUT_PERCENT", "0")
    from batch_runner import run_batch

    batch = [
        payment(
            id=f"pay_same{i}", order_id=f"order_same{i}", error_reason="insufficient_funds",
            customer_email="same@example.com", created_at=_recent(),
        )
        for i in range(3)
    ]
    await run_batch(batch, source="test")
    rows = await database.fetch_all("SELECT recovered, block_rule FROM recovery_results")
    assert sum(r["recovered"] for r in rows) == 1
    assert sum(r["block_rule"] == "contact_cap" for r in rows) == 2
    assert len(await database.fetch_all("SELECT id FROM messages")) == 1


@pytest.mark.anyio
async def test_reimport_skips_payments_already_held_out(db):
    import razorpay_ingest

    await _insert_row(payment_id="pay_ctrl", cohort="holdout")
    out = await razorpay_ingest.with_retry_history([payment(id="pay_ctrl"), payment(id="pay_new")])
    assert [p.id for p in out] == ["pay_new"]


@pytest.mark.anyio
async def test_correct_handoffs_are_not_false_escalations(db, monkeypatch):
    import httpx
    import main

    monkeypatch.setattr(main, "_scheduler_task", None)
    await _insert_row(payment_id="pay_e1", strategy="escalate_to_merchant", cohort=None, fix_category="merchant_setup")
    await _insert_row(payment_id="pay_e2", strategy="escalate_to_merchant", cohort=None, fix_category="still_pending")
    await _insert_row(payment_id="pay_e3", strategy="escalate_to_merchant", cohort=None, fix_category="temporary_glitch")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as client:
        ov = (await client.get("/analytics/overview")).json()
    # Only the glitch could have been recovered automatically: 1 of 3.
    assert ov["false_escalation_rate"] == 33.3


def test_note_uses_indian_digit_grouping():
    assert insights.inr_text(184155) == "1,84,155"
    assert insights.inr_text(10029620) == "1,00,29,620"
    assert insights.inr_text(999) == "999"


@pytest.mark.anyio
async def test_unsent_action_never_counts_as_recovered_money(db, monkeypatch):
    """A treated payment whose link was never created can still be paid on
    the original order: that counts for the lift, not as Aviato's money."""
    import httpx
    import main

    monkeypatch.setattr(main, "_scheduler_task", None)
    await _insert_row(
        payment_id="pay_cap", strategy="send_payment_link", cohort="treated", recovered=0,
        original_order_id="order_cap",
    )
    assert await confirm(entity_id="order_cap", captured_amount=50_000) is not None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t") as client:
        ov = (await client.get("/analytics/overview")).json()
        lift = (await client.get("/analytics/lift")).json()
        history = (await client.get("/batch/history")).json()
    assert ov["confirmed"] == 0 and ov["amount_confirmed"] == 0
    assert history[0]["confirmed"] == 0 and history[0]["confirmed_amount"] == 0
    assert lift["treated"]["paid"] == 1


@pytest.mark.anyio
async def test_payment_deferred_twice_stays_queued(db, monkeypatch):
    """NPCI hours end inside quiet hours: the re-run is deferred again and
    must leave a new pending retry, not vanish."""
    _model_offline(monkeypatch)
    monkeypatch.setenv("AVIATO_HOLDOUT_PERCENT", "0")
    monkeypatch.setenv("AVIATO_QUIET_HOURS", "0-23")
    from batch_runner import run_batch
    from retry_scheduler import process_due_retries

    p = payment(id="pay_twice", order_id="order_twice", error_reason="insufficient_funds", created_at=_recent())
    await run_batch([p], source="test")
    async with database.write() as conn:
        await conn.execute("UPDATE scheduled_retries SET scheduled_for = '2000-01-01T00:00:00+00:00'")
    assert await process_due_retries() == 1
    rows = await database.fetch_all("SELECT status FROM scheduled_retries ORDER BY id")
    assert [r["status"] for r in rows] == ["completed", "pending"]
