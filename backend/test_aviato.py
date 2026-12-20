"""Aviato test suite.

    cd backend
    pip install -r requirements-dev.txt
    pytest -q

No network and no API key required: the two model calls are monkeypatched, and
execution runs in simulation mode. Everything here is deterministic.

The suite is deliberately weighted toward the compliance gate and the money
arithmetic, because those are the two things that must never be quietly wrong:
a stopping rule that fails to fire is a compliance breach, and a
double-counted confirmation is a false revenue claim.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("AVIATO_EXECUTION_MODE", "simulation")
os.environ.setdefault("AVIATO_SCHEDULER_ENABLED", "false")
os.environ.setdefault("AVIATO_DB_PATH", "/tmp/aviato-test.db")
# Tests must not depend on the wall clock (quiet hours) or send real email.
os.environ["AVIATO_QUIET_HOURS"] = "off"
# Set (even to "") before config loads .env: load_dotenv never overrides.
for _var in ("SMTP_USER", "SMTP_APP_PASSWORD", "TEST_CUSTOMER_EMAIL"):
    os.environ[_var] = ""
os.environ["AVIATO_AI_MESSAGES"] = "false"

import config  # noqa: E402
import database  # noqa: E402
from audit import export_csv  # noqa: E402
from batch_generator import generate_batch  # noqa: E402
from classifier import rule_based_fallback as classify_fallback  # noqa: E402
from executor import (  # noqa: E402
    CONVERSION_PRIORS,
    RazorpayError,
    conversion_probability,
    will_convert,
)
from models import (  # noqa: E402
    ALLOWED_STRATEGIES,
    ClassificationResult,
    FailureClass,
    NON_COLLECTING,
    PaymentRecord,
    RecoveryStrategy,
    StoppingRule,
)
from reconcile import extract_capture  # noqa: E402
import razorpay_ingest  # noqa: E402
from stopping_rules import _parse_ts, check_stopping_rules  # noqa: E402
from strategy import rule_based_fallback as strategy_fallback  # noqa: E402

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def payment(**overrides) -> PaymentRecord:
    base = dict(
        id="pay_test_0001",
        order_id="order_test_0001",
        amount=99_900,
        currency="INR",
        method="upi",
        error_code="BAD_REQUEST_ERROR",
        error_description="Payment failed due to UPI timeout",
        status="failed",
        created_at=NOW.isoformat(),
        retry_count=0,
    )
    base.update(overrides)
    return PaymentRecord(**base)


def ago(**kw) -> datetime:
    return NOW - timedelta(**kw)


# ══════════════════════ Timestamp normalisation ══════════════════════
# This is the regression that matters most. The gate receives naive ISO from
# the synthetic generator and `...Z` / offset ISO from operator-supplied data.
# Mixing naive and aware datetimes used to raise TypeError, which was caught
# and swallowed — so on real data the cooldown and recovery-window rules never
# fired at all.


class TestParseTimestamp:
    @pytest.mark.parametrize(
        "raw",
        [
            "2026-06-01T12:00:00+00:00",
            "2026-06-01T12:00:00Z",
            "2026-06-01T12:00:00z",
            "2026-06-01T12:00:00",  # naive -> assumed UTC
            "2026-06-01T17:30:00+05:30",  # IST, same instant
        ],
    )
    def test_all_shapes_normalise_to_the_same_instant(self, raw):
        parsed = _parse_ts(raw)
        assert parsed is not None
        assert parsed.tzinfo is not None
        assert parsed == NOW

    @pytest.mark.parametrize("raw", [None, "", "   ", "not-a-date", "2026-13-45", 12345])
    def test_unusable_input_returns_none(self, raw):
        assert _parse_ts(raw) is None


# ══════════════════════════ Stopping rules ═══════════════════════════


class TestStoppingRules:
    def test_clean_payment_proceeds(self):
        gate = check_stopping_rules(payment(), now=NOW)
        assert gate.proceed
        assert gate.rule is StoppingRule.NONE

    def test_attempt_ceiling(self):
        gate = check_stopping_rules(
            payment(retry_count=config.STOPPING_RULES.max_retries), now=NOW
        )
        assert not gate.proceed
        assert gate.rule is StoppingRule.MAX_RETRIES

    @pytest.mark.parametrize(
        "fmt",
        [
            lambda d: d.isoformat(),  # +00:00
            lambda d: d.isoformat().replace("+00:00", "Z"),  # Z  (the old bug)
            lambda d: d.replace(tzinfo=None).isoformat(),  # naive
            lambda d: d.astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat(),
        ],
    )
    def test_cooldown_fires_for_every_timestamp_format(self, fmt):
        gate = check_stopping_rules(
            payment(retry_count=1, last_retry_at=fmt(ago(minutes=5))), now=NOW
        )
        assert not gate.proceed, "cooldown must fire regardless of tz format"
        assert gate.rule is StoppingRule.COOLDOWN
        assert gate.retry_after_minutes == config.STOPPING_RULES.cooldown_minutes - 5

    def test_cooldown_releases_once_elapsed(self):
        gate = check_stopping_rules(
            payment(
                retry_count=1,
                last_retry_at=ago(minutes=config.STOPPING_RULES.cooldown_minutes + 5).isoformat(),
            ),
            now=NOW,
        )
        assert gate.proceed

    @pytest.mark.parametrize(
        "fmt",
        [
            lambda d: d.isoformat(),
            lambda d: d.isoformat().replace("+00:00", "Z"),
            lambda d: d.replace(tzinfo=None).isoformat(),
        ],
    )
    def test_recovery_window_fires_for_every_timestamp_format(self, fmt):
        gate = check_stopping_rules(payment(created_at=fmt(ago(hours=100))), now=NOW)
        assert not gate.proceed
        assert gate.rule is StoppingRule.RECOVERY_WINDOW

    def test_recovery_floor(self):
        gate = check_stopping_rules(payment(amount=400), now=NOW)
        assert not gate.proceed
        assert gate.rule is StoppingRule.MIN_AMOUNT

    def test_amount_exactly_at_the_floor_proceeds(self):
        gate = check_stopping_rules(
            payment(amount=config.STOPPING_RULES.min_amount_paise), now=NOW
        )
        assert gate.proceed, "the floor is inclusive"

    def test_unparseable_timestamp_blocks_rather_than_passes(self):
        """Fail closed. An unverifiable record must not be acted on."""
        gate = check_stopping_rules(payment(created_at="garbage"), now=NOW)
        assert not gate.proceed
        assert gate.rule is StoppingRule.INVALID_RECORD

    def test_future_last_retry_blocks(self):
        gate = check_stopping_rules(
            payment(retry_count=1, last_retry_at=(NOW + timedelta(hours=2)).isoformat()),
            now=NOW,
        )
        assert not gate.proceed
        assert gate.rule is StoppingRule.INVALID_RECORD

    def test_rule_precedence_ceiling_before_cooldown(self):
        gate = check_stopping_rules(
            payment(retry_count=5, last_retry_at=ago(minutes=1).isoformat()), now=NOW
        )
        assert gate.rule is StoppingRule.MAX_RETRIES


# ═════════════════════════ Deterministic triage ══════════════════════


class TestClassifierFallback:
    @pytest.mark.parametrize(
        "kwargs,expected",
        [
            (dict(status="created", error_code=None), FailureClass.CHECKOUT_ABANDON),
            (dict(method="emandate"), FailureClass.MANDATE_FAILURE),
            (dict(method="nach"), FailureClass.MANDATE_FAILURE),
            (dict(method="subscription"), FailureClass.SUBSCRIPTION_LAPSE),
            (dict(method="recurring"), FailureClass.SUBSCRIPTION_LAPSE),
            (dict(method="upi"), FailureClass.UPI_FAILURE),
            (
                dict(method="card", error_code="BAD_REQUEST_ERROR"),
                FailureClass.CARD_DECLINE,
            ),
            (
                dict(method="netbanking", error_code="GATEWAY_ERROR"),
                FailureClass.BANK_TIMEOUT,
            ),
            (dict(method="wallet", error_code="WEIRD"), FailureClass.UNKNOWN),
        ],
    )
    def test_matches_the_documented_rule_order(self, kwargs, expected):
        assert classify_fallback(payment(**kwargs)) is expected

    def test_abandon_beats_the_method_rules(self):
        """Rule 1 outranks rule 2: an abandoned emandate is still an abandon."""
        assert (
            classify_fallback(payment(method="emandate", status="created", error_code=None))
            is FailureClass.CHECKOUT_ABANDON
        )


class TestStrategyFallback:
    def _classification(self, failure_class, confidence=0.9):
        return ClassificationResult(
            payment_id="pay_test_0001",
            failure_class=failure_class,
            confidence=confidence,
            reasoning="test",
        )

    @pytest.mark.parametrize("failure_class", list(FailureClass))
    def test_always_returns_an_allowed_strategy(self, failure_class):
        chosen = strategy_fallback(self._classification(failure_class), payment())
        assert chosen in ALLOWED_STRATEGIES[failure_class]

    def test_low_value_unknown_is_written_off(self):
        chosen = strategy_fallback(
            self._classification(FailureClass.UNKNOWN), payment(amount=19_900)
        )
        assert chosen is RecoveryStrategy.WRITE_OFF

    def test_high_value_unknown_goes_to_a_human(self):
        chosen = strategy_fallback(
            self._classification(FailureClass.UNKNOWN), payment(amount=850_000)
        )
        assert chosen is RecoveryStrategy.ESCALATE

    def test_late_attempts_prefer_the_handoff(self):
        late_retry_count = max(1, config.STOPPING_RULES.max_retries - 1)
        chosen = strategy_fallback(
            self._classification(FailureClass.MANDATE_FAILURE),
            payment(amount=1_200_000, retry_count=late_retry_count),
        )
        assert chosen is RecoveryStrategy.ESCALATE


# ═══════════════════════ The conversion model ════════════════════════


class TestConversionModel:
    @pytest.mark.parametrize("strategy", list(RecoveryStrategy))
    def test_probability_is_always_a_valid_probability(self, strategy):
        for amount in (100, 50_000, 500_000, 5_000_000):
            for retries in range(4):
                p = conversion_probability(
                    strategy, payment(amount=amount, retry_count=retries)
                )
                assert 0.0 <= p <= 0.95

    @pytest.mark.parametrize("strategy", sorted(NON_COLLECTING, key=lambda s: s.value))
    def test_handoffs_never_convert(self, strategy):
        assert conversion_probability(strategy, payment()) == 0.0
        assert not will_convert(strategy, payment())

    def test_each_retry_lowers_the_odds(self):
        probs = [
            conversion_probability(RecoveryStrategy.RETRY_SAME, payment(retry_count=n))
            for n in range(4)
        ]
        assert probs == sorted(probs, reverse=True)
        assert probs[0] > probs[-1]

    def test_same_rail_retry_beats_an_abandoned_cart_nudge(self):
        """The priors must encode real recovery economics, not be uniform."""
        assert conversion_probability(
            RecoveryStrategy.RETRY_SAME, payment()
        ) > conversion_probability(RecoveryStrategy.SEND_RECOVERY_LINK, payment())

    def test_priors_are_not_all_the_same(self):
        collecting = {
            s: p for s, p in CONVERSION_PRIORS.items() if s not in NON_COLLECTING
        }
        assert len(set(collecting.values())) > 1

    def test_settlement_is_deterministic(self):
        p = payment(id="pay_stable_id")
        first = [will_convert(s, p) for s in RecoveryStrategy]
        for _ in range(5):
            assert [will_convert(s, p) for s in RecoveryStrategy] == first

    def test_outcomes_vary_across_payments(self):
        """A model that always says yes (or always no) proves nothing."""
        outcomes = [
            will_convert(RecoveryStrategy.SEND_PAYMENT_LINK, payment(id=f"pay_{i:04d}"))
            for i in range(400)
        ]
        assert 0 < sum(outcomes) < len(outcomes)


# ════════════════════════ Webhook extraction ═════════════════════════


class TestWebhookExtraction:
    def test_payment_captured_matches_on_order_id(self):
        got = extract_capture(
            "payment.captured",
            {"payload": {"payment": {"entity": {"order_id": "order_abc", "amount": 5000}}}},
        )
        assert got == {
            "entity_id": "order_abc",
            "reference_id": None,
            "captured_amount": 5000,
        }

    def test_payment_link_paid_matches_on_the_link_id(self):
        """The regression: link recoveries store `plink_…`, not an order id.

        Matching only on order id meant every send_payment_link and
        send_recovery_link recovery was permanently stuck at "initiated".
        """
        got = extract_capture(
            "payment_link.paid",
            {
                "payload": {
                    "payment_link": {
                        "entity": {
                            "id": "plink_xyz",
                            "reference_id": "rec_1",
                            "amount": 9000,
                            "amount_paid": 9000,
                        }
                    }
                }
            },
        )
        assert got["entity_id"] == "plink_xyz"
        assert got["captured_amount"] == 9000

    def test_order_paid_and_subscription_charged_are_handled(self):
        assert (
            extract_capture(
                "order.paid",
                {"payload": {"order": {"entity": {"id": "order_1", "amount_paid": 100}}}},
            )["entity_id"]
            == "order_1"
        )
        assert (
            extract_capture(
                "subscription.charged",
                {"payload": {"payment": {"entity": {"order_id": "order_2", "amount": 1}}}},
            )["entity_id"]
            == "order_2"
        )

    @pytest.mark.parametrize(
        "event", ["payment.failed", "refund.created", "", "nonsense.event"]
    )
    def test_irrelevant_events_are_ignored(self, event):
        assert extract_capture(event, {"payload": {}}) is None

    def test_malformed_payload_does_not_raise(self):
        for body in ({}, {"payload": None}, {"payload": {"payment": {}}}):
            extract_capture("payment.captured", body)


# ═══════════════════════════ Razorpay ingest ══════════════════════════


def _razorpay_payment(
    *, id="pay_abc123", status="failed", order_id="order_abc123", **overrides
):
    base = {
        "id": id,
        "order_id": order_id,
        "amount": 49900,
        "currency": "INR",
        "method": "upi",
        "status": status,
        "error_code": "BAD_REQUEST_ERROR",
        "error_description": "UPI timeout",
        "created_at": int(NOW.timestamp()),
        "contact": "+919845012345",
        "email": "shopper@example.com",
    }
    base.update(overrides)
    return base


@pytest.mark.anyio
@pytest.mark.usefixtures("db")  # ingest reads Aviato's own retry history
class TestRazorpayIngest:
    async def test_refuses_without_credentials(self, monkeypatch):
        monkeypatch.setattr(razorpay_ingest, "RAZORPAY_CONFIGURED", False)
        with pytest.raises(RazorpayError):
            await razorpay_ingest.fetch_recoverable_payments(10)

    async def test_keeps_only_recoverable_statuses(self, monkeypatch):
        monkeypatch.setattr(razorpay_ingest, "RAZORPAY_CONFIGURED", True)

        items = [
            _razorpay_payment(id="pay_1", status="failed"),
            _razorpay_payment(id="pay_2", status="captured"),
            _razorpay_payment(id="pay_3", status="created"),
            _razorpay_payment(id="pay_4", status="refunded"),
        ]

        async def fake_get(path, params):
            return {"items": items}

        monkeypatch.setattr(razorpay_ingest, "_get", fake_get)
        records, scanned = await razorpay_ingest.fetch_recoverable_payments(10)

        assert scanned == 4
        assert {r.id for r in records} == {"pay_1", "pay_3"}
        assert all(r.retry_count == 0 and r.last_retry_at is None for r in records)

    async def test_maps_fields_and_falls_back_when_order_id_is_missing(self, monkeypatch):
        monkeypatch.setattr(razorpay_ingest, "RAZORPAY_CONFIGURED", True)
        item = _razorpay_payment(order_id=None, contact="", email=None)

        async def fake_get(path, params):
            return {"items": [item]}

        monkeypatch.setattr(razorpay_ingest, "_get", fake_get)
        records, _ = await razorpay_ingest.fetch_recoverable_payments(10)

        record = records[0]
        assert record.order_id == "order_unlinked_pay_abc123"
        assert record.customer_contact is None
        assert record.customer_email is None
        assert record.created_at == NOW.isoformat()

    async def test_stops_once_limit_reached_without_a_second_page(self, monkeypatch):
        monkeypatch.setattr(razorpay_ingest, "RAZORPAY_CONFIGURED", True)
        calls = []

        async def fake_get(path, params):
            calls.append(params)
            return {
                "items": [
                    _razorpay_payment(id=f"pay_{i}", status="failed") for i in range(100)
                ]
            }

        monkeypatch.setattr(razorpay_ingest, "_get", fake_get)
        records, scanned = await razorpay_ingest.fetch_recoverable_payments(5)

        assert len(records) == 5
        assert scanned == 100
        assert len(calls) == 1

    async def test_deduplicates_repeated_ids_across_pages(self, monkeypatch):
        monkeypatch.setattr(razorpay_ingest, "RAZORPAY_CONFIGURED", True)
        page_one = [_razorpay_payment(id="pay_dup", status="failed")] * 100
        page_two = [_razorpay_payment(id="pay_new", status="failed")]
        pages = [page_one, page_two]

        async def fake_get(path, params):
            return {"items": pages.pop(0)}

        monkeypatch.setattr(razorpay_ingest, "_get", fake_get)
        records, scanned = await razorpay_ingest.fetch_recoverable_payments(50)

        assert scanned == 101
        assert [r.id for r in records] == ["pay_dup", "pay_new"]


# ═════════════════════════ Batch generation ══════════════════════════


class TestBatchGenerator:
    def test_is_reproducible_under_a_seed_and_clock(self):
        a = generate_batch(30, seed=7, now=NOW)
        b = generate_batch(30, seed=7, now=NOW)
        assert [p.model_dump() for p in a] == [p.model_dump() for p in b]

    def test_a_different_seed_gives_a_different_batch(self):
        a = generate_batch(30, seed=7, now=NOW)
        b = generate_batch(30, seed=8, now=NOW)
        assert [p.id for p in a] != [p.id for p in b]

    def test_unseeded_batches_are_not_identical(self):
        assert [p.id for p in generate_batch(8)] != [p.id for p in generate_batch(8)]

    def test_respects_the_size_cap(self):
        assert len(generate_batch(10_000, seed=1)) == config.STOPPING_RULES.max_batch_size

    def test_timestamps_are_all_timezone_aware(self):
        for p in generate_batch(60, seed=3):
            assert _parse_ts(p.created_at) is not None
            assert "+" in p.created_at or p.created_at.endswith("Z")
            if p.last_retry_at:
                assert _parse_ts(p.last_retry_at) is not None

    def test_a_payment_is_never_retried_before_it_existed(self):
        for p in generate_batch(200, seed=11):
            if p.last_retry_at:
                assert _parse_ts(p.last_retry_at) >= _parse_ts(p.created_at)

    def test_every_failure_class_is_reachable(self):
        classes = {classify_fallback(p) for p in generate_batch(200, seed=5)}
        assert FailureClass.UNKNOWN not in classes or len(classes) >= 5
        for expected in (
            FailureClass.UPI_FAILURE,
            FailureClass.CARD_DECLINE,
            FailureClass.BANK_TIMEOUT,
            FailureClass.CHECKOUT_ABANDON,
            FailureClass.MANDATE_FAILURE,
            FailureClass.SUBSCRIPTION_LAPSE,
        ):
            assert expected in classes

    def test_the_batch_actually_exercises_the_stopping_rules(self):
        """A batch of purely recoverable payments would prove nothing."""
        batch = generate_batch(200, seed=13)
        fired = {
            check_stopping_rules(p).rule
            for p in batch
            if not check_stopping_rules(p).proceed
        }
        assert StoppingRule.COOLDOWN in fired
        assert StoppingRule.MAX_RETRIES in fired
        assert StoppingRule.MIN_AMOUNT in fired
        assert StoppingRule.RECOVERY_WINDOW in fired

    def test_most_of_a_batch_is_still_actionable(self):
        batch = generate_batch(200, seed=17)
        blocked = sum(1 for p in batch if not check_stopping_rules(p).proceed)
        assert 0.05 < blocked / len(batch) < 0.45


# ═══════════════════════ Model / schema guards ═══════════════════════


class TestModels:
    def test_negative_amounts_are_rejected(self):
        with pytest.raises(Exception):
            payment(amount=-1)

    def test_unknown_fields_are_rejected(self):
        with pytest.raises(Exception):
            PaymentRecord(
                id="a",
                order_id="b",
                amount=1000,
                method="upi",
                status="failed",
                created_at=NOW.isoformat(),
                injected_field="surprise",
            )

    def test_method_and_currency_are_normalised(self):
        p = payment(method="  UPI  ", currency="inr")
        assert p.method == "upi"
        assert p.currency == "INR"

    def test_every_failure_class_has_an_allow_list(self):
        for failure_class in FailureClass:
            assert ALLOWED_STRATEGIES[failure_class], failure_class

    def test_amount_inr_converts_from_paise(self):
        assert payment(amount=99_900).amount_inr == 999.0


# ══════════════════════ Persistence & the API ════════════════════════


@pytest.fixture
async def db(tmp_path, monkeypatch):
    """A fresh database per test."""
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"), raising=False)
    monkeypatch.setattr(database, "_conn", None)
    await database.init_db()
    yield
    await database.close_db()


@pytest.mark.anyio
async def test_confirmation_is_idempotent(db):
    """A webhook delivered twice must not double-count the money."""
    from reconcile import confirm

    async with database.write() as conn:
        await conn.execute(
            """INSERT INTO recovery_results
                   (batch_id, payment_id, failure_class, strategy, recovered,
                    confirmed, settlement_status, amount, original_amount,
                    razorpay_entity_id, timestamp)
               VALUES ('b1','p1','upi_failure','retry_same_method',1,0,'pending',
                       50000,50000,'order_1',?)""",
            (NOW.isoformat(),),
        )

    first = await confirm(entity_id="order_1", captured_amount=50_000)
    assert first is not None and first["confirmed_amount"] == 50_000

    second = await confirm(entity_id="order_1", captured_amount=50_000)
    assert second is None, "a replayed webhook must not confirm twice"

    row = await database.fetch_one(
        "SELECT SUM(confirmed) c, SUM(confirmed_amount) a FROM recovery_results"
    )
    assert row["c"] == 1 and row["a"] == 50_000


@pytest.mark.anyio
async def test_confirmed_amount_never_exceeds_what_was_placed(db):
    """Do not trust a webhook that claims more than we put into recovery."""
    from reconcile import confirm

    async with database.write() as conn:
        await conn.execute(
            """INSERT INTO recovery_results
                   (batch_id, payment_id, strategy, recovered, confirmed,
                    settlement_status, amount, original_amount,
                    razorpay_entity_id, timestamp)
               VALUES ('b1','p2','retry_same_method',1,0,'pending',
                       10000,10000,'order_2',?)""",
            (NOW.isoformat(),),
        )

    result = await confirm(entity_id="order_2", captured_amount=999_999_99)
    assert result["confirmed_amount"] == 10_000


@pytest.mark.anyio
async def test_unmatched_capture_is_a_no_op(db):
    from reconcile import confirm

    assert await confirm(entity_id="order_that_does_not_exist") is None


@pytest.mark.anyio
async def test_audit_csv_flattens_the_nested_details(db):
    from audit import log

    await log(
        "p3",
        "classify_done",
        batch_id="b1",
        decision="upi_failure",
        outcome="model",
        details={"confidence": 0.93, "reasoning": "Contains, a comma and \"quotes\""},
    )
    csv_text = await export_csv(batch_id="b1")
    header, *rows = csv_text.strip().splitlines()
    assert "confidence" in header and "details_json" in header
    assert "0.93" in csv_text
    # Correct escaping means the embedded comma does not create a new column.
    import csv as _csv
    import io as _io

    parsed = list(_csv.DictReader(_io.StringIO(csv_text)))
    assert parsed[0]["payment_id"] == "p3"
    assert "Contains, a comma" in parsed[0]["reason"]


@pytest.mark.anyio
async def test_full_batch_runs_end_to_end_without_the_model(db, monkeypatch):
    """Drive the whole loop with the model forced offline.

    Proves the deterministic fallback path keeps a batch alive, and that the
    stored arithmetic is internally consistent.
    """
    import claude_client

    async def unavailable(**_kwargs):
        raise claude_client.ModelUnavailable("offline for this test")

    monkeypatch.setattr("classifier.structured", unavailable)
    monkeypatch.setattr("strategy.structured", unavailable)

    from batch_runner import run_batch

    batch = generate_batch(12, seed=42)
    summary = await run_batch(batch, source="test")

    assert summary.total == 12
    # Eligible = acted on (initiated / failed). Held-out payments are counted
    # apart; with the skipped ones they make up the whole batch.
    assert summary.eligible == summary.initiated + summary.failed
    assert summary.skipped + summary.eligible + summary.held_out == summary.total
    assert 0.0 <= summary.recovery_rate <= 100.0
    assert summary.total_amount_initiated >= 0

    rows = await database.fetch_all(
        "SELECT * FROM recovery_results WHERE batch_id = ?", (summary.batch_id,)
    )
    assert len(rows) == 12
    # A blocked payment must record which rule stopped it and place no money.
    for row in rows:
        if row["strategy"] == "blocked":
            assert row["block_rule"] and row["block_reason"]
            assert row["amount"] == 0 and row["recovered"] == 0
        else:
            assert row["original_amount"] > 0

    # The retry history must round-trip into the stored row — the settlement
    # model reads it back and decays the conversion odds per prior attempt,
    # so a lost retry_count would silently overstate simulated recoveries.
    by_id = {r["payment_id"]: r for r in rows}
    for p in batch:
        assert by_id[p.id]["retry_count"] == p.retry_count

    # Every payment left an audit trail, and the gate check came first.
    for row in rows:
        trail = await database.fetch_all(
            "SELECT action FROM audit_log WHERE payment_id = ? ORDER BY id",
            (row["payment_id"],),
        )
        actions = [t["action"] for t in trail]
        assert actions, f"no audit trail for {row['payment_id']}"
        assert actions[0] == "gate_check"
        if row["strategy"] == "holdout":
            # The control group is diagnosed but never acted on or messaged.
            assert "execute_start" not in actions
            assert "message" not in actions
            assert row["cohort"] == "holdout" and row["recovered"] == 0
        elif row["strategy"] != "blocked":
            # The decision is logged before the action it authorises.
            assert actions.index("execute_start") < actions.index("execute_done")
            assert actions.index("strategy_selected") < actions.index("execute_start")


@pytest.mark.anyio
async def test_api_surface(db, monkeypatch):
    """Exercise the HTTP layer over an in-process ASGI transport."""
    import httpx
    from httpx import ASGITransport

    import main

    monkeypatch.setattr(main, "_scheduler_task", None)

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["service"] == "aviato"

        cfg = (await client.get("/config")).json()
        assert cfg["execution_mode"] == "simulation"
        assert cfg["stopping_rules"]["max_retries"] == config.STOPPING_RULES.max_retries

        # Size validation.
        assert (await client.get("/batch/preview?size=0")).status_code == 422
        assert (await client.get("/batch/preview?size=99999")).status_code == 422
        preview = (await client.get("/batch/preview?size=5")).json()
        assert preview["count"] == 5

        # Oversized custom batch is refused, not truncated.
        too_many = {
            "payments": [
                {
                    "id": f"p{i}",
                    "order_id": "o",
                    "amount": 99_900,
                    "method": "upi",
                    "status": "failed",
                    "created_at": NOW.isoformat(),
                }
                for i in range(201)
            ]
        }
        assert (await client.post("/batch/stream", json=too_many)).status_code == 413

        # Malformed record is rejected with the offending field named.
        bad = await client.post(
            "/batch/stream",
            json={"payments": [{"id": "x", "order_id": "o", "amount": -1,
                                "method": "upi", "status": "failed",
                                "created_at": NOW.isoformat()}]},
        )
        assert bad.status_code == 422
        assert "amount" in json.dumps(bad.json())

        assert (await client.get("/batch/does-not-exist")).status_code == 404
        assert (await client.get("/batch/history")).json() == []

        overview = (await client.get("/analytics/overview")).json()
        assert overview["payments"] == 0
        assert overview["initiation_rate"] == 0.0

        for path in ("/analytics/by-class", "/analytics/by-strategy",
                     "/escalated", "/scheduler/queue", "/audit"):
            assert (await client.get(path)).status_code == 200, path

        assert (
            await client.post("/escalated/nope/resolve", json={"note": "x"})
        ).status_code == 404

        # CSV export is served as a download.
        export = await client.get("/audit/export?batch_id=b1")
        assert export.status_code == 200
        assert "text/csv" in export.headers["content-type"]
        assert "attachment" in export.headers["content-disposition"]


@pytest.mark.anyio
async def test_webhook_rejects_a_bad_signature(db, monkeypatch):
    import httpx
    from httpx import ASGITransport

    import main

    monkeypatch.setattr(config, "RAZORPAY_WEBHOOK_SECRET", "shhh")
    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/webhook/razorpay",
            json={"event": "payment.captured", "payload": {}},
            headers={"X-Razorpay-Signature": "wrong"},
        )
        assert resp.status_code == 400


@pytest.mark.anyio
async def test_deferred_retry_is_not_queued_twice(db):
    from retry_scheduler import schedule_cooldown_retry

    p = payment(id="pay_dupe", retry_count=1)
    assert await schedule_cooldown_retry(p, "b1", 25) is True
    assert await schedule_cooldown_retry(p, "b1", 25) is False, "must de-duplicate"

    rows = await database.fetch_all(
        "SELECT * FROM scheduled_retries WHERE payment_id = 'pay_dupe'"
    )
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempt"] == 1


@pytest.fixture
def anyio_backend():
    return "asyncio"
