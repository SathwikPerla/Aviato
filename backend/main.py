"""Aviato — AI revenue recovery API.

Endpoint map
------------
  GET  /health                          liveness + execution mode
  GET  /config                          compliance envelope and model config
  GET  /batch/preview                   synthetic batch without running it
  GET  /ingest/razorpay                 pull real failed payments from Razorpay
  POST /batch/run                       run a synthetic batch, return summary
  GET  /batch/stream                    run a synthetic batch over SSE
  POST /batch/stream                    run an operator-supplied batch over SSE
  GET  /batch/history                   every batch, newest first
  GET  /batch/{id}                      one batch in full
  GET  /analytics/overview              lifetime measured-money metrics
  GET  /analytics/by-class              per-failure-class performance
  GET  /analytics/by-strategy           per-strategy performance
  GET  /escalated                       payments awaiting merchant action
  POST /escalated/{id}/resolve          merchant closes an escalation
  GET  /scheduler/queue                 deferred-retry queue
  GET  /audit                           audit trail
  GET  /audit/export                    audit trail as CSV
  POST /webhook/razorpay                capture signal from Razorpay
  POST /dev/*                           local-only helpers
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
from typing import AsyncGenerator, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, StreamingResponse

import config
from audit import export_csv, get_audit_trail, log, utc_now
from batch_generator import generate_batch
from batch_runner import run_batch, run_batch_streaming
from claude_client import close_client, is_configured as claude_configured, usage_snapshot
from database import close_db, fetch_all, fetch_one, healthy, init_db, write
from executor import RazorpayError, close_http_client
from holdout import holdout_percent, lift_report
from insights import build_facts, template_note, write_note
from messaging import email_configured, email_settings
from models import CustomBatchRequest, ResolveEscalationRequest
from outreach_rules import quiet_hours
from razorpay_ingest import fetch_recoverable_payments
from reconcile import confirm, extract_capture, settle_simulated
from retry_scheduler import process_due_retries, scheduler_loop

_scheduler_task: Optional[asyncio.Task] = None


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler_task

    # Refuse to start if the operator explicitly asked for live execution but
    # the credentials to do it safely are missing. Silently downgrading to
    # simulation here would mean reporting simulated money as real.
    if config.LIVE_REQUESTED_EXPLICITLY and not config.RAZORPAY_CONFIGURED:
        raise RuntimeError(
            "AVIATO_EXECUTION_MODE=live but RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET "
            "are not set. Add real test credentials, or unset the variable to "
            "run in simulation mode."
        )

    await init_db()

    print(f"[aviato] v{config.VERSION} — execution mode: {config.EXECUTION_MODE}")
    print(f"[aviato] model: {config.ANTHROPIC_MODEL}")
    if not claude_configured():
        print(
            "[aviato] WARNING: ANTHROPIC_API_KEY is not set — the agent will "
            "fall back to deterministic rule-based triage for every payment."
        )
    if config.IS_SIMULATION:
        print(
            "[aviato] simulation mode: no outbound Razorpay calls will be made. "
            "Set RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET to go live."
        )
    if config.CORS_ALLOW_ALL:
        print("[aviato] WARNING: CORS is open to all origins (AVIATO_CORS_ORIGINS=*)")

    if config.SCHEDULER_ENABLED:
        _scheduler_task = asyncio.create_task(scheduler_loop())

    try:
        yield
    finally:
        if _scheduler_task:
            _scheduler_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await _scheduler_task
        await close_http_client()
        await close_client()
        await close_db()


app = FastAPI(
    title="Aviato — AI Revenue Recovery",
    description=(
        "Classifies failed payments, picks a compliant recovery action, "
        "executes it, and reports how much money actually came back."
    ),
    version=config.VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=not config.CORS_ALLOW_ALL,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Razorpay-Signature"],
)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def require_dev() -> None:
    """Guard for /dev endpoints so they cannot be reached in a deployment."""
    if not config.DEV_ENDPOINTS_ENABLED:
        raise HTTPException(
            status_code=404, detail="Development endpoints are disabled"
        )


def _sse(stream: AsyncGenerator[dict, None]) -> StreamingResponse:
    async def body() -> AsyncGenerator[str, None]:
        try:
            async for event in stream:
                yield f"data: {json.dumps(event, default=str)}\n\n"
        except asyncio.CancelledError:  # client disconnected
            raise
        except Exception as exc:  # surface the failure to the dashboard
            payload = {"type": "error", "payment_id": "-", "error": str(exc)[:200]}
            yield f"data: {json.dumps(payload)}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'aborted': True})}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream", headers=SSE_HEADERS)


# ───────────────────────────── Meta ────────────────────────────────


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": config.SERVICE,
        "version": config.VERSION,
        "execution_mode": config.EXECUTION_MODE,
        "database": "ok" if await healthy() else "unavailable",
        "model": config.ANTHROPIC_MODEL,
    }


@app.get("/config")
async def get_config():
    """Everything the dashboard needs to describe the agent's limits."""
    window = quiet_hours()
    settings = email_settings()
    return {
        **config.public_config(),
        "token_usage": usage_snapshot(),
        "holdout_percent": holdout_percent(),
        "claude_configured": claude_configured(),
        "quiet_hours_ist": f"{window[0]:02d}:00-{window[1]:02d}:00" if window else None,
        "email": {
            "configured": email_configured(),
            "max_per_batch": settings["max_per_batch"],
            "ai_written": settings["ai_copy"] and claude_configured(),
        },
    }


# ──────────────────────────── Batches ──────────────────────────────


def _validate_size(size: int) -> int:
    cap = config.STOPPING_RULES.max_batch_size
    if size < 1 or size > cap:
        raise HTTPException(
            status_code=422,
            detail=f"size must be between 1 and {cap}",
        )
    return size


@app.get("/batch/preview")
async def preview_batch(size: int = Query(10, ge=1, le=200)):
    batch = generate_batch(_validate_size(size))
    return {"count": len(batch), "payments": [p.model_dump() for p in batch]}


@app.get("/ingest/razorpay")
async def ingest_razorpay(limit: int = Query(20, ge=1, le=200)):
    """Pull the merchant's own recent failed/abandoned payments from Razorpay.

    Read-only — this never creates or modifies anything in the Razorpay
    account, so it runs regardless of `EXECUTION_MODE`. It only needs real
    credentials, since there is nothing to "simulate" about listing a
    merchant's actual payment history.
    """
    try:
        records, scanned = await fetch_recoverable_payments(limit)
    except RazorpayError as exc:
        raise HTTPException(status_code=400 if exc.permanent else 502, detail=str(exc))
    return {
        "count": len(records),
        "scanned": scanned,
        "payments": [p.model_dump() for p in records],
    }


@app.post("/batch/run")
async def run_recovery_batch(size: int = Query(20, ge=1, le=200)):
    batch = generate_batch(_validate_size(size))
    summary = await run_batch(batch)
    return summary.model_dump()


@app.get("/batch/stream")
async def stream_synthetic_batch(size: int = Query(10, ge=1, le=200)):
    batch = generate_batch(_validate_size(size))
    return _sse(run_batch_streaming(batch, source="synthetic"))


@app.post("/batch/stream")
async def stream_custom_batch(payload: CustomBatchRequest):
    """Run an operator's own payment records.

    The body is validated by `CustomBatchRequest`, so a malformed record is
    rejected with a 422 naming the offending field rather than failing
    halfway through a batch.
    """
    cap = config.STOPPING_RULES.max_batch_size
    if len(payload.payments) > cap:
        raise HTTPException(
            status_code=413,
            detail=f"Batch too large: {len(payload.payments)} payments (max {cap})",
        )

    # Reject duplicate ids up front — two rows for one payment would double
    # count the money.
    seen, deduped = set(), []
    for record in payload.payments:
        if record.id in seen:
            continue
        seen.add(record.id)
        deduped.append(record)

    return _sse(run_batch_streaming(deduped, source="custom"))


@app.get("/batch/history")
async def batch_history(limit: int = Query(50, ge=1, le=200)):
    """Every batch, newest first.

    `recovery_rate` is computed here — over *eligible* payments, excluding
    those a stopping rule blocked — so the dashboard and the batch report can
    never show two different rates for the same batch.
    """
    rows = await fetch_all(
        """SELECT r.batch_id                                    AS batch_id,
                  COUNT(*)                                      AS total,
                  SUM(r.recovered)                              AS initiated,
                  SUM(CASE WHEN r.recovered = 1 THEN r.confirmed ELSE 0 END)        AS confirmed,
                  SUM(r.amount)                                 AS total_amount_initiated,
                  SUM(CASE WHEN r.recovered = 1 THEN r.confirmed_amount ELSE 0 END) AS confirmed_amount,
                  SUM(CASE WHEN r.strategy = 'blocked' THEN 1 ELSE 0 END) AS skipped,
                  SUM(CASE WHEN r.cohort = 'holdout' THEN 1 ELSE 0 END)   AS held_out,
                  MIN(r.timestamp)                              AS first_seen,
                  b.started_at                                  AS started_at,
                  b.finished_at                                 AS finished_at,
                  b.execution_mode                              AS execution_mode,
                  b.source                                      AS source
             FROM recovery_results r
             LEFT JOIN batches b ON b.batch_id = r.batch_id
            GROUP BY r.batch_id
            ORDER BY COALESCE(b.started_at, MIN(r.timestamp)) DESC
            LIMIT ?""",
        (limit,),
    )

    history = []
    for row in rows:
        total = row["total"] or 0
        skipped = row["skipped"] or 0
        initiated = row["initiated"] or 0
        held_out = row["held_out"] or 0
        # Held-out customers who paid on their own are not Aviato's money.
        eligible = total - skipped - held_out
        history.append(
            {
                "batch_id": row["batch_id"],
                "total": total,
                "initiated": initiated,
                "confirmed": row["confirmed"] or 0,
                "skipped": skipped,
                "held_out": held_out,
                "eligible": eligible,
                "failed": max(0, eligible - initiated),
                "total_amount_initiated": row["total_amount_initiated"] or 0,
                "confirmed_amount": row["confirmed_amount"] or 0,
                "recovery_rate": round(initiated / eligible * 100, 1) if eligible else 0.0,
                "execution_mode": row["execution_mode"] or config.EXECUTION_MODE,
                "source": row["source"] or "synthetic",
                "started_at": row["started_at"] or row["first_seen"],
                "finished_at": row["finished_at"],
            }
        )
    return history


@app.get("/batch/{batch_id}")
async def batch_detail(batch_id: str):
    results = await fetch_all(
        "SELECT * FROM recovery_results WHERE batch_id = ? ORDER BY timestamp ASC, id ASC",
        (batch_id,),
    )
    if not results:
        raise HTTPException(status_code=404, detail="Batch not found")

    meta = await fetch_one("SELECT * FROM batches WHERE batch_id = ?", (batch_id,))

    total = len(results)
    skipped = sum(1 for r in results if r["strategy"] == "blocked")
    # Held-out rows are the control group: never Aviato's recovered money.
    treated = [r for r in results if r.get("cohort") != "holdout"]
    held_out = total - len(treated)
    eligible = total - skipped - held_out
    initiated = sum(r["recovered"] or 0 for r in treated)
    # Confirmed money is Aviato's only where it actually sent something; a
    # failed or never-sent action can still see the customer pay on their own.
    confirmed = sum(r["confirmed"] or 0 for r in treated if r["recovered"])
    amount_initiated = sum(r["amount"] or 0 for r in treated)
    amount_confirmed = sum(r["confirmed_amount"] or 0 for r in treated if r["recovered"])

    by_class: dict = {}
    by_strategy: dict = {}
    for row in treated:
        for bucket, key in (
            (by_class, row["failure_class"] or "unknown"),
            (by_strategy, row["strategy"] or "unknown"),
        ):
            stats = bucket.setdefault(key, {"total": 0, "initiated": 0, "confirmed": 0})
            stats["total"] += 1
            stats["initiated"] += row["recovered"] or 0
            stats["confirmed"] += (row["confirmed"] or 0) if row["recovered"] else 0

    return {
        "batch_id": batch_id,
        "execution_mode": (meta or {}).get("execution_mode") or config.EXECUTION_MODE,
        "source": (meta or {}).get("source") or "synthetic",
        "started_at": (meta or {}).get("started_at") or results[0]["timestamp"],
        "finished_at": (meta or {}).get("finished_at"),
        "total": total,
        "eligible": eligible,
        "initiated": initiated,
        "confirmed": confirmed,
        "failed": max(0, eligible - initiated),
        "skipped": skipped,
        "held_out": held_out,
        "total_amount_initiated": amount_initiated,
        "confirmed_amount": amount_confirmed,
        "recovery_rate": round(initiated / eligible * 100, 1) if eligible else 0.0,
        "confirmation_rate": round(confirmed / initiated * 100, 1) if initiated else 0.0,
        "by_failure_class": by_class,
        "by_strategy": by_strategy,
        "results": results,
    }


# ─────────────────────────── Analytics ─────────────────────────────


@app.get("/analytics/overview")
async def analytics_overview():
    """Lifetime measured-money metrics.

    `false_escalation_rate` is the metric a merchant actually cares about:
    of everything the agent handed to a human, how much did it hand over
    without ever attempting an automated recovery it was allowed to attempt.
    A high number means the agent is dumping work on people unnecessarily.
    """
    # Held-out (control group) rows never count as Aviato's recovered money;
    # they are reported separately at /analytics/lift.
    totals = await fetch_one(
        """SELECT COUNT(*)                                              AS payments,
                  COUNT(DISTINCT batch_id)                              AS batches,
                  SUM(recovered)                                        AS initiated,
                  SUM(CASE WHEN recovered = 1 THEN confirmed ELSE 0 END) AS confirmed,
                  SUM(amount)                                           AS amount_initiated,
                  SUM(CASE WHEN recovered = 1 THEN confirmed_amount ELSE 0 END)
                                                                        AS amount_confirmed,
                  SUM(CASE WHEN cohort = 'holdout' THEN 1 ELSE 0 END)   AS held_out,
                  SUM(CASE WHEN strategy = 'blocked' THEN 1 ELSE 0 END) AS blocked_by_rule,
                  SUM(CASE WHEN strategy = 'escalate_to_merchant' THEN 1 ELSE 0 END) AS escalated,
                  SUM(CASE WHEN strategy = 'write_off' THEN 1 ELSE 0 END)            AS written_off,
                  -- "False" = handed to a person with no attempt although an
                  -- automatic recovery was possible. Merchant-setup errors,
                  -- still-pending payments and broken mandates are supposed to
                  -- go to a person, so they are not false escalations.
                  SUM(CASE WHEN strategy = 'escalate_to_merchant' AND retry_count = 0
                            AND COALESCE(fix_category, 'unclear') NOT IN
                                ('merchant_setup', 'still_pending', 'mandate_issue', 'already_paid')
                           THEN 1 ELSE 0 END)                           AS escalated_untried
             FROM recovery_results"""
    ) or {}

    payments = totals.get("payments") or 0
    blocked = totals.get("blocked_by_rule") or 0
    held_out = totals.get("held_out") or 0
    eligible = payments - blocked - held_out
    initiated = totals.get("initiated") or 0
    confirmed = totals.get("confirmed") or 0
    escalated = totals.get("escalated") or 0
    escalated_untried = totals.get("escalated_untried") or 0

    pct = lambda num, den: round(num / den * 100, 1) if den else 0.0

    return {
        "batches": totals.get("batches") or 0,
        "payments": payments,
        "eligible": eligible,
        "initiated": initiated,
        "confirmed": confirmed,
        "skipped": blocked,
        "held_out": held_out,
        "blocked_by_rule": blocked,
        "escalated": escalated,
        "written_off": totals.get("written_off") or 0,
        "amount_initiated": totals.get("amount_initiated") or 0,
        "amount_confirmed": totals.get("amount_confirmed") or 0,
        "initiation_rate": pct(initiated, eligible),
        "confirmation_rate": pct(confirmed, initiated),
        "escalation_rate": pct(escalated, eligible),
        "false_escalation_rate": pct(escalated_untried, escalated),
        "execution_mode": config.EXECUTION_MODE,
    }


@app.get("/analytics/lift")
async def analytics_lift():
    """Did contacting customers actually help? Treated vs held-out groups.

    One row per payment, so a payment replayed in two batches is counted
    once, and counted as paid if any of its rows was confirmed. The cohort
    is a hash of the payment id, so it is the same on every row.
    """
    rows = await fetch_all(
        """SELECT MAX(cohort)          AS cohort,
                  MAX(confirmed)       AS confirmed,
                  MAX(original_amount) AS original_amount,
                  MAX(simulated)       AS simulated
             FROM recovery_results
            WHERE cohort IS NOT NULL
            GROUP BY payment_id"""
    )
    report = lift_report(rows)
    report["limitations"] = (
        "A payment counts as paid only when Razorpay confirms it on the "
        "original order or on Aviato's link. A customer who pays through a "
        "brand-new order is not seen, in either group. The interval is a "
        "95% Newcombe interval for a single look; checking the dashboard "
        "again and again inflates the chance of a false 'helped'."
    )
    report["simulated"] = any(r["simulated"] for r in rows)
    if report["simulated"]:
        report["assumption_note"] = (
            "Simulation: whether customers pay is modelled with assumed rates "
            "(holdout.SELF_PAY_PRIORS and executor.CONVERSION_PRIORS), not "
            "measured. Run in live mode for a real measurement."
        )
    return report


@app.get("/analytics/diagnosis")
async def analytics_diagnosis():
    """How payments were diagnosed (rules / ai / fallback) and the fix mix."""
    by = await fetch_all(
        """SELECT COALESCE(diagnosed_by, 'rules') AS diagnosed_by, COUNT(*) AS n
             FROM recovery_results
            WHERE strategy != 'blocked'
            GROUP BY diagnosed_by"""
    )
    fixes = await fetch_all(
        """SELECT COALESCE(fix_category, 'unclear') AS fix_category, COUNT(*) AS n,
                  SUM(original_amount) AS amount
             FROM recovery_results
            WHERE strategy != 'blocked'
            GROUP BY fix_category
            ORDER BY n DESC"""
    )
    total = sum(r["n"] for r in by)
    ai = sum(r["n"] for r in by if r["diagnosed_by"] == "ai")
    return {
        "total": total,
        "by": {r["diagnosed_by"]: r["n"] for r in by},
        "ai_share": round(ai / total * 100, 1) if total else 0.0,
        "fix_categories": fixes,
    }


@app.get("/outbox")
async def outbox(limit: int = Query(50, ge=1, le=500), batch_id: Optional[str] = None):
    """Every customer message Aviato sent or would have sent (dry run)."""
    if batch_id:
        return await fetch_all(
            "SELECT * FROM messages WHERE batch_id = ? ORDER BY id DESC LIMIT ?",
            (batch_id, limit),
        )
    return await fetch_all("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/insights/report")
async def insights_report(days: int = Query(7, ge=1, le=90)):
    """The merchant's failure report: facts plus the built-in summary."""
    facts = await build_facts(days)
    return {"facts": facts, "note": template_note(facts)}


@app.post("/insights/note")
async def insights_note(days: int = Query(7, ge=1, le=90)):
    """Ask Claude to write the note (one model call). POST so a page load
    never spends tokens by accident."""
    facts = await build_facts(days)
    return {"facts": facts, "note": await write_note(facts)}


def _rate_rows(rows: list[dict], key: str) -> list[dict]:
    out = []
    for row in rows:
        total = row["total"] or 0
        initiated = row["initiated"] or 0
        out.append(
            {
                key: row[key],
                "total": total,
                "initiated": initiated,
                "confirmed": row["confirmed"] or 0,
                "total_amount": row["total_amount"] or 0,
                "confirmed_amount": row["confirmed_amount"] or 0,
                "initiation_rate": round(initiated / total * 100, 1) if total else 0.0,
            }
        )
    return out


@app.get("/analytics/by-class")
async def analytics_by_class():
    rows = await fetch_all(
        """SELECT failure_class,
                  COUNT(*)              AS total,
                  SUM(recovered)        AS initiated,
                  SUM(CASE WHEN recovered = 1 THEN confirmed ELSE 0 END)        AS confirmed,
                  SUM(amount)           AS total_amount,
                  SUM(CASE WHEN recovered = 1 THEN confirmed_amount ELSE 0 END) AS confirmed_amount
             FROM recovery_results
            WHERE COALESCE(cohort, '') != 'holdout'
            GROUP BY failure_class
            ORDER BY total DESC"""
    )
    return _rate_rows(rows, "failure_class")


@app.get("/analytics/by-strategy")
async def analytics_by_strategy():
    rows = await fetch_all(
        """SELECT strategy,
                  COUNT(*)              AS total,
                  SUM(recovered)        AS initiated,
                  SUM(CASE WHEN recovered = 1 THEN confirmed ELSE 0 END)        AS confirmed,
                  SUM(amount)           AS total_amount,
                  SUM(CASE WHEN recovered = 1 THEN confirmed_amount ELSE 0 END) AS confirmed_amount
             FROM recovery_results
            WHERE strategy NOT IN ('blocked', 'holdout')
            GROUP BY strategy
            ORDER BY total DESC"""
    )
    return _rate_rows(rows, "strategy")


# ───────────────────────── Escalation queue ────────────────────────


@app.get("/escalated")
async def escalated_payments(limit: int = Query(100, ge=1, le=500)):
    # `original_amount` — not `amount` — is what the merchant needs to see:
    # a hand-off places nothing into recovery, so `amount` is 0 by design,
    # while the payment itself may be worth thousands.
    return await fetch_all(
        """SELECT payment_id, batch_id, failure_class, strategy, method,
                  original_amount AS amount, original_amount, retry_count,
                  resolved, resolution_note, resolved_at, timestamp
             FROM recovery_results
            WHERE strategy = 'escalate_to_merchant'
            ORDER BY resolved ASC, timestamp DESC
            LIMIT ?""",
        (limit,),
    )


@app.post("/escalated/{payment_id}/resolve")
async def resolve_escalation(payment_id: str, body: ResolveEscalationRequest):
    """Merchant closes the loop on an escalated payment.

    This is what makes escalation a *hand-off* rather than a dead end: the
    resolution is recorded against the payment and appended to the audit
    trail, so the queue reflects outstanding human work.
    """
    row = await fetch_one(
        """SELECT id FROM recovery_results
            WHERE payment_id = ? AND strategy = 'escalate_to_merchant'
            ORDER BY timestamp DESC LIMIT 1""",
        (payment_id,),
    )
    if not row:
        raise HTTPException(
            status_code=404, detail="No escalated payment with that id"
        )

    resolved_at = utc_now()
    async with write() as conn:
        await conn.execute(
            """UPDATE recovery_results
                  SET resolved = 1, resolution_note = ?, resolved_at = ?
                WHERE id = ?""",
            (body.note[:512], resolved_at, row["id"]),
        )

    await log(
        payment_id,
        "escalation_resolved",
        decision="merchant_action",
        outcome="resolved",
        details={"note": body.note[:512], "resolved_at": resolved_at},
    )
    return {"status": "resolved", "payment_id": payment_id, "resolved_at": resolved_at}


# ────────────────────────────── Queue ──────────────────────────────


@app.get("/scheduler/queue")
async def scheduler_queue(limit: int = Query(100, ge=1, le=500)):
    return await fetch_all(
        """SELECT id, payment_id, original_batch_id, scheduled_for, status,
                  attempt, result_batch_id, last_error, processed_at, created_at
             FROM scheduled_retries
            ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'processing' THEN 1 ELSE 2 END,
                     scheduled_for ASC
            LIMIT ?""",
        (limit,),
    )


# ────────────────────────────── Audit ──────────────────────────────


@app.get("/audit")
async def audit_log(
    payment_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    limit: int = Query(200, ge=1, le=2000),
):
    return await get_audit_trail(payment_id=payment_id, batch_id=batch_id, limit=limit)


@app.get("/audit/export")
async def audit_export(
    batch_id: Optional[str] = None, payment_id: Optional[str] = None
):
    """The audit trail as a CSV a compliance reviewer can open."""
    csv_text = await export_csv(batch_id=batch_id, payment_id=payment_id)
    stem = batch_id or payment_id or "all"
    return PlainTextResponse(
        csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="aviato-audit-{stem}.csv"'
        },
    )


# ───────────────────────────── Webhook ─────────────────────────────


@app.post("/webhook/razorpay")
async def razorpay_webhook(request: Request):
    """Capture signal from Razorpay — the only thing that confirms money.

    Handles `payment.captured`, `payment_link.paid`, `order.paid` and
    `subscription.charged`. The payment-link events matter: link-based
    recoveries store a `plink_…` id, so matching only on order id (as the
    original implementation did) meant they could never be confirmed.
    """
    body = await request.body()
    signature = request.headers.get("X-Razorpay-Signature", "")

    if config.RAZORPAY_WEBHOOK_SECRET:
        expected = hmac.new(
            config.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise HTTPException(status_code=400, detail="Invalid webhook signature")
    elif config.EXECUTION_MODE == "live":
        # Unsigned webhooks in live mode would let anyone mark money as
        # recovered. Refuse rather than trust it.
        raise HTTPException(
            status_code=503,
            detail="RAZORPAY_WEBHOOK_SECRET is not configured; refusing unverified webhooks",
        )

    try:
        payload = json.loads(body)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Body is not valid JSON")

    event = payload.get("event", "")
    capture = extract_capture(event, payload)
    if not capture:
        return {"status": "ignored", "event": event}

    result = await confirm(**capture, source=f"webhook:{event}")
    return {
        "status": "confirmed" if result else "no_match",
        "event": event,
        "payment_id": (result or {}).get("payment_id"),
    }


# ──────────────────────── Development helpers ──────────────────────


@app.post("/dev/simulate-capture/{payment_id}", dependencies=[Depends(require_dev)])
async def simulate_capture(payment_id: str):
    """Pretend Razorpay confirmed this payment — drives the same code path."""
    result = await confirm(
        payment_id=payment_id, source="dev:simulate-capture", simulated=True
    )
    if not result:
        raise HTTPException(
            status_code=404,
            detail="No initiated, unconfirmed recovery found for that payment",
        )
    return {
        "status": "confirmed",
        "payment_id": payment_id,
        "amount": result["confirmed_amount"],
    }


@app.post("/dev/scheduler/run-now", dependencies=[Depends(require_dev)])
async def scheduler_run_now():
    """Process every due retry and settle simulated recoveries immediately."""
    retried = await process_due_retries()
    settled = await settle_simulated() if config.IS_SIMULATION else 0
    return {"processed": retried, "settled": settled}
