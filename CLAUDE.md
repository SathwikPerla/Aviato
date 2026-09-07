# aviato — Razorpay Buildathon 2026

## What We're Building

**Project Name:** Aviato  
**Track:** 03 — AI Revenue Recovery  
**Builder:** Sathwik Perla 
**Timeline:** 5 days  
**Prize at stake:** Direct Razorpay internship at ₹75k/month stipend

### One-line pitch
Given a batch of failed/dropped payments, the agent classifies why each failed, picks the right recovery action, executes it within compliance bounds, and shows a dashboard with exactly how much money was recovered and why.

### The full agentic loop (this is what the judges want to see)
**detect → diagnose → intervene → audit**

---

## Track 03 Bar (what judges are evaluating)

From the official brief:
> Don't just identify the problem. Show measured money recovered across a batch, with compliant escalation, stopping rules, and an audit trail.

Every submission feature should serve one of these four things:
1. Measured money recovered across a batch
2. Compliant escalation
3. Stopping rules
4. Audit trail

---

## Tech Stack

| Layer | Tech |
|-------|------|
| Agent + backend | Python (FastAPI) |
| LLM brain | Anthropic Claude API (`claude-opus-5`) |
| Frontend dashboard | React 19 + Vite |
| Data / audit trail | SQLite |
| Payments | Razorpay Test APIs |

---

## What aviato Handles (failure types)

aviato covers the full scope the track mentions:

1. **Payment failures** — bank timeout, UPI failure, card decline
2. **Checkout abandonment** — user dropped before completing
3. **Failed subscriptions** — recurring payment lapsed
4. **UPI mandate retries** — AutoPay mandate failed (very India-specific, very Razorpay-native)

Each failure type has its own recovery strategy — this is the core of the agent.

---

## Recovery Strategy per Failure Class

| Failure Class | Agent Action |
|---------------|-------------|
| Bank timeout | Retry with same method after cooldown |
| UPI failure | Retry UPI or offer alternative payment link |
| Card decline | Send payment link with alternate method prompt |
| Checkout abandon | Send recovery link with time-bound offer |
| Subscription lapse | Retry mandate + notify merchant |
| Mandate failure | Sequence retries per NPCI rules |

---

## Stopping Rules (compliance — judges look for this)

- Max 4 retry attempts per payment
- Minimum 45-min cooldown between retries
- Skip if amount below ₹15 threshold
- No retries after 96 hours
- Escalate to merchant dashboard if all retries fail
- Every action logged to audit trail before execution

---

## What Makes aviato Strong

- Covers 4 failure types, not just one
- Agent executes decisions, doesn't just diagnose
- Multi-channel interventions (retry + payment link + escalation)
- UPI mandate retry sequencer — India-specific, Razorpay-native
- Metrics dashboard with recovery %, money recovered, false escalation rate

---

## 3-Day Execution Plan

### Day 1 — Foundation
- [ ] Razorpay test account setup, get `key_id` + `key_secret`
- [ ] Repo structure + FastAPI skeleton
- [ ] Razorpay SDK integration (payments, orders, subscriptions)
- [ ] Synthetic batch generator: simulate 50-100 failed payments with realistic error codes

### Day 2 — The Agent (core work)
- [ ] Failure classifier — Claude analyzes error code + metadata → returns failure class
- [ ] Recovery strategy engine — maps failure class to action
- [ ] Execution layer — calls Razorpay test APIs to attempt recovery
- [ ] Stopping rules enforcement
- [ ] Audit trail — every decision + action logged to SQLite before execution

### Day 3 — Polish + Submit
- [ ] Dashboard — batch summary, money recovered, recovery rate by class, exceptions
- [ ] Record 5-min pitch video
- [ ] Clean GitHub README
- [ ] Fill submission form

---

## Submission Checklist

- [ ] Selected Track: Track 03
- [ ] Project Name: Aviato
- [ ] Project Objectives / What does it solve
- [ ] GitHub Repository URL
- [ ] 5-min Pitch Video Link
- [ ] Build Challenges & Technical Obstacles (document as you build)

---

## Razorpay Test API Setup

1. Sign up at razorpay.com (free)
2. You land in test mode by default
3. Settings → API Keys → Generate Test Key
4. Save `key_id` and `key_secret` in a `.env` file (never commit this)

Key APIs to use:
- `POST /v1/orders` — create orders
- `POST /v1/payments/{id}/capture` — capture payment
- `GET /v1/payments` — list payments (for batch ingestion)
- `POST /v1/payments/{id}/refund` — refunds
- `GET /v1/subscriptions` — subscription failures

---

## Coding Notes

- Use the Anthropic Claude API for the LLM brain — the agent reasoning/classification
- Model: `claude-opus-5` (override with `ANTHROPIC_MODEL`; get a key at console.anthropic.com)
- Use the official `anthropic` Python SDK — `AsyncAnthropic`, never raw HTTP
- Every LLM call returns structured output: `client.messages.parse(output_format=<PydanticModel>)`
  so a malformed response fails validation instead of poisoning the audit trail
- Put the stable few-shot guidance in the `system` block with a `cache_control`
  breakpoint; keep only the per-payment data in the user turn (prompt caching)
- Classification and strategy selection run at `output_config={"effort": "low"}` —
  they are narrow enum-constrained decisions that do not repay deep reasoning
- SQLite for audit trail — WAL mode for concurrent writes
- `.env` for all secrets, `.env.example` committed to repo
