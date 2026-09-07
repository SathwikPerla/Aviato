<div align="center">

# Aviato

**AI revenue recovery for Razorpay** · Razorpay Buildathon 2026 · Track 03

*Detect → Diagnose → Intervene → Audit*

</div>

---

Every Indian D2C business loses a slice of its revenue to payments that simply
did not complete. A bank gateway timed out. A card was declined. A UPI mandate
lapsed. A customer opened checkout and walked away. Individually they are
noise; across a month they are a real line on the P&L, and almost nobody works
them systematically because doing it properly means judgement calls — *this*
failure deserves an immediate retry, *that* one needs a different rail, and
*this* one should be left alone.

Aviato is an agent that works that queue. Give it a batch of failed payments
and it diagnoses why each one failed, picks the recovery action that fits,
executes it against the Razorpay API, and reports how much money actually came
back — with every decision written down before it was acted on.

It is built to be *auditable first*. The interesting engineering here is not
"an LLM classifies a payment"; it is the compliance envelope around that, the
separation between money we *tried* to recover and money that *arrived*, and
the audit trail you could hand to a compliance reviewer.

---

## Contents

- [What makes it non-trivial](#what-makes-it-non-trivial)
- [The agent loop](#the-agent-loop)
- [Failure classes and recovery strategies](#failure-classes-and-recovery-strategies)
- [Stopping rules](#stopping-rules-the-compliance-envelope)
- [Measuring money honestly](#measuring-money-honestly)
- [Simulation mode vs live mode](#simulation-mode-vs-live-mode)
- [Setup](#setup)
- [Razorpay setup, step by step](#razorpay-setup-step-by-step)
- [Environment variables](#environment-variables)
- [API reference](#api-reference)
- [Design system](#design-system)
- [Tests](#tests)
- [Project layout](#project-layout)
- [Known limitations](#known-limitations)

---

## What makes it non-trivial

**Four rules run before the model does.** Attempt ceiling, cooldown, a ₹15
recovery floor, and a 96-hour window. A payment that fails the gate costs
nothing — no model call, no outbound payment call — and the block is recorded
with the specific rule that fired.

**A cooldown block is not a discard.** A payment stopped by the 45-minute
cooldown is queued and automatically re-run once the window expires. That is
what makes the cooldown a *stopping rule* rather than dropped work.

**Escalation is a hand-off, not a dead end.** When the agent gives up it puts
the payment in a merchant queue with the amount at stake, and a merchant can
resolve it with a note. The dashboard tracks a **false escalation rate** — of
everything handed to a human, how much was handed over without a single
automated attempt. That is the number that tells you whether the agent is
actually helping or just creating work.

**Initiated ≠ recovered.** These are two separate figures throughout, and only
a capture signal can move the second one. See
[Measuring money honestly](#measuring-money-honestly).

**It runs safely with no payment credentials at all.** Without Razorpay keys
Aviato boots into simulation mode and never makes an outbound call, so a
60-payment demo cannot litter a real account. Simulated settlement drives the
*same* reconciliation code that a real webhook drives.

---

## The agent loop

```
   batch in
      │
      ▼
┌─────────────────┐   blocked   ┌──────────────────────────────┐
│ 1. GATE         │────────────▶│ audit + (if cooldown) queue  │
│    4 rules      │             │ for automatic retry          │
└────────┬────────┘             └──────────────────────────────┘
         │ proceeds
         ▼
┌─────────────────┐
│ 2. DIAGNOSE     │  Claude → failure class + confidence + reasoning
└────────┬────────┘
         ▼
┌─────────────────┐
│ 3. STRATEGY     │  Claude → one action from a per-class allow-list
└────────┬────────┘
         ▼
┌─────────────────┐
│ 4. EXECUTE      │  Razorpay order / payment link — or a hand-off
└────────┬────────┘
         ▼
┌─────────────────┐
│ 5. RECONCILE    │  webhook (live) or settlement model (simulation)
└─────────────────┘   → confirmed money
```

Every stage appends to the audit trail **before** the action it authorises.

Both model calls use the Anthropic SDK's structured output
(`client.messages.parse(output_format=<PydanticModel>)`), so a malformed
response fails validation rather than reaching the database. The stable
few-shot domain guidance sits in the `system` block behind a `cache_control`
breakpoint, so across a batch it is written to the prompt cache once and read
for the rest. Both calls run at `effort: "low"` — they are narrow,
enum-constrained decisions that do not repay deep reasoning.

**If Claude is unreachable, the batch does not die.** Each step falls back to a
deterministic rule engine that mirrors the prompt's own documented rules, and
the audit trail records `fallback: true` so a rule-based decision is never
mistaken for a model decision.

**Payments are processed concurrently** (`AVIATO_LLM_CONCURRENCY`, default 8)
while each individual payment's event sequence stays strictly ordered. Progress
is driven by a server-stamped `completed` counter, so the dashboard's bar only
ever moves forward.

---

## Failure classes and recovery strategies

| Failure class | What it means | Allowed actions |
|---|---|---|
| `bank_timeout` | `GATEWAY_ERROR` on netbanking/card — transient | retry same rail · payment link |
| `upi_failure` | UPI app or NPCI did not complete | retry same rail · retry alternate |
| `card_decline` | Issuing bank rejected the card | payment link · retry alternate |
| `checkout_abandon` | `status=created`, customer never paid | time-bound recovery link |
| `subscription_lapse` | Stored credential expired | retry mandate · escalate |
| `mandate_failure` | NACH / eMandate debit rejected | retry mandate · escalate |
| `unknown` | Cause not determinable | escalate · write off |

The allow-list is enforced **in code**, not only described in the prompt. If
the model names an action outside it, the choice is coerced to the most
conservative allowed option and `coerced_from` records the attempt — so the
override shows up in the audit trail instead of vanishing.

---

## Stopping rules (the compliance envelope)

| Rule | Limit | Behaviour when it fires |
|---|---|---|
| Attempt ceiling | 4 attempts | Hand off to the merchant queue |
| Cooldown | 45 minutes | Queue for automatic retry when the window expires |
| Recovery floor | ₹15 | Skip — chasing it costs more than the amount |
| Recovery window | 96 hours | Stop permanently |

All four are configurable and served at `GET /config`, so the dashboard shows
the live envelope rather than hardcoded copy.

Two extra guarantees worth naming:

- **Unverifiable records fail closed.** A payment whose `created_at` or
  `last_retry_at` cannot be parsed — or is in the future — is *blocked*, not
  waved through. The gate never acts on a record whose history it cannot prove.
- **Timestamps are normalised before comparison.** Operator-supplied data
  arrives as `...Z` or with an offset; the synthetic generator emits UTC.
  Everything is converted to timezone-aware UTC first, so all four rules apply
  identically to every input shape.

---

## Measuring money honestly

Two numbers, deliberately never merged:

| Metric | Meaning |
|---|---|
| **Initiated** | The agent successfully created a recovery action (an order or a payment link). |
| **Confirmed** | A capture signal arrived. This, and only this, is revenue. |

`recovery_rate` is computed **server-side** over *eligible* payments — the
batch minus those a stopping rule blocked — and the dashboard renders that
value verbatim. Blocking a ₹4 payment is correct behaviour and should not be
counted as a recovery failure.

The only code path that can mark money as confirmed is `reconcile.confirm()`.
It is idempotent (a webhook delivered twice cannot double-count) and it caps
the confirmed amount at what was actually placed into recovery (a webhook
cannot claim more than we attempted). In live mode the trigger is a signed
Razorpay webhook; in simulation it is the settlement model. Same function, same
columns, same audit entries.

`escalate_to_merchant` and `write_off` are hand-offs, not collections — they
never add to the recovered figure.

---

## Simulation mode vs live mode

| | simulation | live |
|---|---|---|
| Razorpay calls | none | real orders + payment links |
| Needs Razorpay keys | no | yes |
| Confirmations from | the settlement model | signed Razorpay webhooks |
| Rows marked | `simulated = 1`, badged `SIM` in the UI | `simulated = 0` |

Mode is chosen by `AVIATO_EXECUTION_MODE`:

- `auto` *(default)* — live when Razorpay credentials are present, else simulation.
- `simulation` — never calls Razorpay, whatever else is configured.
- `live` — always calls Razorpay; **startup fails** if credentials are missing,
  rather than silently downgrading and reporting simulated money as real.

> **Note:** once you put real keys in `.env`, `auto` resolves to **live** and
> every batch creates real objects in your Razorpay account. For demos and
> recordings, set `AVIATO_EXECUTION_MODE=simulation` explicitly — it is faster,
> reproducible, and leaves no residue.

### About the settlement model

Simulation does not claim every initiated action succeeds — that would make the
headline number meaningless. Each strategy carries a conversion prior (a
same-rail retry after a transient bank timeout recovers far more often than an
abandoned-cart nudge), adjusted down for each prior attempt and slightly for
very large amounts. The outcome is seeded from the payment id, so a batch
replays to the same numbers instead of drifting between runs.

These priors are **modelled, not measured** — they are a plausible stand-in so
the pipeline can be exercised end-to-end, and every row they touch is flagged
`simulated`. Only live mode produces figures you should quote.

---

## Setup

**Prerequisites** — Python 3.11+ (tested to 3.14), Node 18+ (tested on 24),
and an [Anthropic API key](https://console.anthropic.com/). A Razorpay account
is optional.

```bash
cp .env.example .env
# then edit .env and add ANTHROPIC_API_KEY
```

### Backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

uvicorn main:app --reload          # http://localhost:8000
```

On boot it prints the resolved execution mode. Sanity check:

```bash
curl -s localhost:8000/health | python3 -m json.tool
```

### Frontend

```bash
cd frontend
npm install
npm run dev                        # http://localhost:5173
```

If the API is not on `localhost:8000`, create `frontend/.env.local`:

```
VITE_API_BASE=http://localhost:8000
```

### First run

Open the dashboard, choose a batch size, and hit **Run**. You will watch the
agent work each payment over a live stream: the compliance gate, the
classification with its confidence, the chosen strategy, and the outcome. When
it finishes you land on the batch report, where any row expands into its full
audit trail.

---

## Razorpay setup, step by step

Everything below is **test mode**. No real money moves.

### 1. Get test API keys

1. Sign up at [razorpay.com](https://razorpay.com) — you land in **Test Mode**
   by default. Check the toggle in the top bar reads *Test Mode*.
2. Go to **Settings → API Keys → Generate Test Key**.
3. Copy both values into `.env`:

```
RAZORPAY_KEY_ID=rzp_test_xxxxxxxxxxxxxx
RAZORPAY_KEY_SECRET=xxxxxxxxxxxxxxxxxxxxxxxx
```

The secret is shown **once** — if you lose it, regenerate. A test key always
starts with `rzp_test_`; Aviato refuses to treat anything else as configured.

Restart the backend and confirm:

```bash
curl -s localhost:8000/config | python3 -c "import sys,json;print(json.load(sys.stdin)['execution_mode'])"
# -> live
```

### 2. Set up the webhook (required for the Confirmed metric)

In live mode a signed webhook is the **only** thing that can mark money as
recovered, and Aviato **refuses unsigned webhooks** — without this step
Confirmed stays at zero by design.

Razorpay needs a publicly reachable URL, so tunnel your local server:

```bash
# any tunnel works; ngrok is the usual choice
ngrok http 8000
```

Then in the Razorpay dashboard:

1. **Settings → Webhooks → Add New Webhook**
2. **Webhook URL**: `https://<your-tunnel>.ngrok-free.app/webhook/razorpay`
3. **Secret**: invent a strong string and paste the *same* value into `.env`
   as `RAZORPAY_WEBHOOK_SECRET`
4. **Active Events** — tick these four:
   - `payment.captured`
   - `payment_link.paid`
   - `order.paid`
   - `subscription.charged`
5. Save, then restart the backend.

> Ticking `payment_link.paid` matters. Link-based recoveries are tracked by
> their `plink_…` id, and Razorpay's `payment.captured` payload carries an
> `order_id` instead — so without that event, every payment-link recovery would
> sit at "initiated" forever.

### 3. Complete a test payment to see a confirmation

1. Run a batch. Open a row whose strategy was **Payment Link** and copy the
   `short_url` from its audit trail.
2. Open the link and pay with a Razorpay
   [test card](https://razorpay.com/docs/payments/payments/test-card-details/) —
   e.g. `4111 1111 1111 1111`, any future expiry, any CVV.
3. The webhook fires, `reconcile.confirm()` runs, and **Confirmed** increments
   on the dashboard with the captured amount.

No tunnel handy? The same code path is reachable locally:

```bash
curl -X POST localhost:8000/dev/simulate-capture/<payment_id>
```

### 4. Optional: use your own real failure data

A batch enters Aviato three ways, from most to least synthetic:

1. **Synthetic** — the generator on the landing page, for a demo with no
   real account behind it.
2. **Razorpay import** — the **Razorpay** tab in the Custom Batch modal
   (`GET /ingest/razorpay?limit=N`). Reads your own account directly: scans
   your most recent payments and keeps the ones with `status` of `failed`
   or `created` (checkout opened, never completed) — the two states this
   agent can act on. Read-only; it never creates or modifies anything, so it
   works with a plain test key and no other setup.
3. **CSV / JSON paste** — the **CSV** / **JSON** tabs, for failure data that
   lives outside Razorpay (a data warehouse export, another PSP). Minimum
   columns: `method`, `amount` (paise), `status`, `error_code`,
   `error_description`, `retry_count`. Add `customer_email` /
   `customer_contact` and payment links will carry reminders.

---

## Environment variables

### Required

| Variable | Notes |
|---|---|
| `ANTHROPIC_API_KEY` | The agent's reasoning layer. [console.anthropic.com](https://console.anthropic.com/) |

Without it Aviato still runs, but every payment is triaged by the deterministic
fallback rather than the model.

### Razorpay (omit to stay in simulation)

| Variable | Notes |
|---|---|
| `RAZORPAY_KEY_ID` | `rzp_test_…` — Settings → API Keys |
| `RAZORPAY_KEY_SECRET` | Shown once at generation |
| `RAZORPAY_WEBHOOK_SECRET` | Required for Confirmed in live mode; unsigned webhooks are rejected |

### Behaviour

| Variable | Default | Notes |
|---|---|---|
| `AVIATO_EXECUTION_MODE` | `auto` | `auto` · `simulation` · `live` |
| `ANTHROPIC_MODEL` | `claude-opus-5` | `claude-haiku-4-5` is much faster/cheaper for a large live demo |
| `AVIATO_LLM_CONCURRENCY` | `8` | Payments reasoned about at once |
| `AVIATO_LLM_TIMEOUT_SECONDS` | `60` | Per model call |
| `AVIATO_LLM_MAX_ATTEMPTS` | `3` | Retries on rate-limit / 5xx / timeout |
| `AVIATO_RAZORPAY_TIMEOUT_SECONDS` | `15` | Per Razorpay call |

### Compliance envelope

| Variable | Default |
|---|---|
| `AVIATO_MAX_RETRIES` | `4` |
| `AVIATO_COOLDOWN_MINUTES` | `45` |
| `AVIATO_MIN_AMOUNT_PAISE` | `1500` (₹15) |
| `AVIATO_MAX_AGE_HOURS` | `96` |
| `AVIATO_MAX_BATCH_SIZE` | `200` |

### Server

| Variable | Default | Notes |
|---|---|---|
| `AVIATO_CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated allow-list, not `*` |
| `AVIATO_DEV_ENDPOINTS` | `true` | Set `false` in production to unmount `/dev/*` |
| `AVIATO_SCHEDULER_ENABLED` | `true` | Deferred retries + simulated settlement |
| `AVIATO_SCHEDULER_POLL_SECONDS` | `60` | |
| `AVIATO_DB_PATH` | `backend/aviato.db` | |
| `VITE_API_BASE` | `http://localhost:8000` | Frontend only — put in `frontend/.env.local` |

---

## API reference

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Liveness, execution mode, database status |
| `GET` | `/config` | Compliance envelope, model, token spend so far |
| `GET` | `/batch/preview?size=N` | Generate a synthetic batch without running it |
| `GET` | `/ingest/razorpay?limit=N` | Read-only: pull real failed/abandoned payments from your Razorpay account |
| `POST` | `/batch/run?size=N` | Run a synthetic batch, return the summary |
| `GET` | `/batch/stream?size=N` | Run a synthetic batch over SSE |
| `POST` | `/batch/stream` | Run an operator-supplied batch over SSE (max 200) |
| `GET` | `/batch/history` | Every batch, newest first |
| `GET` | `/batch/{id}` | One batch in full, including per-payment rows |
| `GET` | `/analytics/overview` | Lifetime metrics incl. false escalation rate |
| `GET` | `/analytics/by-class` | Performance per failure class |
| `GET` | `/analytics/by-strategy` | Performance per strategy |
| `GET` | `/escalated` | Merchant queue, with the amount at stake |
| `POST` | `/escalated/{id}/resolve` | Merchant closes an escalation with a note |
| `GET` | `/scheduler/queue` | Deferred-retry queue |
| `GET` | `/audit` | Audit trail, by payment or batch |
| `GET` | `/audit/export` | Audit trail as CSV |
| `POST` | `/webhook/razorpay` | Signed capture signal from Razorpay |
| `POST` | `/dev/simulate-capture/{id}` | Local: fake a capture |
| `POST` | `/dev/scheduler/run-now` | Local: drain the retry queue now |

Interactive docs at `http://localhost:8000/docs`.

---

## Design system

The interface uses the **Amber Twilight** palette:

| Role | Hex | OKLCH hue |
|---|---|---|
| Primary — amber | `#E39A4B` | 65.5° |
| Secondary — terracotta | `#B8543F` | 33.4° |
| Accent — plum | `#3D2545` | 317.3° |
| Neutral — cream | `#F8EBD9` | 76.2° |

Every surface, border and ink step is generated on one of those four hues, so
the product reads as a single sunset system. Tokens live in
`frontend/src/index.css` (CSS custom properties) and `frontend/src/theme.js`
(the JS mirror); no component contains a hex literal.

**Failure-class colour is grouped by recovery posture, not by arbitrary hue** —
amber means *the same rail should work on a retry*, terracotta means *this needs
a different rail*, plum means *no automated action is left*, sand means
*customer-side*. That tells an operator something the label alone does not.

The three saturated families were validated with an OKLab colour-vision
checker rather than by eye: worst **all-pairs** separation is ΔE 13.9 under
deuteranopia and ΔE 16.0 for normal vision, and all three clear 3:1 contrast
against both dark surfaces. The class label is rendered next to the swatch in
every single usage, so colour is reinforcement and never the identity channel.

Two honest notes on the palette: a four-hue *categorical* set is not achievable
within this brand — amber, gold and terracotta sit too close on the hue wheel
to clear the normal-vision floor at equal lightness, which is why the fourth
family is a lightness-separated neutral instead of a fourth hue. And bar
charts use a single amber fill: the bar's length already encodes the magnitude,
so colouring it by threshold would double-encode one variable.

---

## Tests

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

90 tests, no network and no API key needed — the model calls are monkeypatched
and execution runs in simulation. The suite is weighted toward the two things
that must never be quietly wrong: the compliance gate (every rule, against
every timestamp format, including the fail-closed cases) and the money
arithmetic (confirmation idempotency, the amount cap, initiated-vs-confirmed
consistency). It also asserts that a generated batch actually *fires* all four
stopping rules, and that the settlement model neither always succeeds nor
always fails.

---

## Project layout

```
aviato/
├── backend/
│   ├── main.py               FastAPI app — every endpoint
│   ├── config.py             execution mode, compliance envelope, tuning
│   ├── models.py             Pydantic models incl. the two LLM schemas
│   ├── database.py           SQLite schema, indexes, shared connection
│   ├── audit.py              the append-only audit trail + CSV export
│   ├── claude_client.py      Anthropic client: structured output, caching, retries
│   ├── classifier.py         step 2 — diagnose (+ deterministic fallback)
│   ├── strategy.py           step 3 — choose the action (+ fallback)
│   ├── stopping_rules.py     step 1 — the compliance gate
│   ├── executor.py           step 4 — Razorpay / simulation
│   ├── reconcile.py          step 5 — the only path to "confirmed"
│   ├── retry_scheduler.py    deferred retries + simulated settlement
│   ├── batch_generator.py    synthetic batches with a realistic compliance mix
│   ├── razorpay_ingest.py    step 0 — pull real failed payments from a live account
│   ├── batch_runner.py       the agent loop (one implementation)
│   └── test_aviato.py        the suite
├── frontend/
│   └── src/
│       ├── index.css         Amber Twilight tokens
│       ├── theme.js          the JS token mirror + formatters
│       ├── api.js            API wrapper with abort timeouts
│       └── pages/            Landing · Dashboard · BatchDetail · CustomBatchModal
├── .env.example
└── README.md
```

---

## Known limitations

- **The simulation settlement priors are modelled, not measured.** They exist
  so the pipeline can be exercised without a payment account. Quote live-mode
  numbers only.
- **`retry_alternate_method` creates a fresh order rather than forcing a
  specific rail.** Razorpay decides the available methods at checkout; the
  agent's contribution is offering a new attempt, not dictating the instrument.
- **Deferred retries live in SQLite and run in-process.** Fine for a single
  instance; a multi-instance deployment would want a real queue.
- **No auth on the API.** It is designed to sit behind one, and `/dev/*` can be
  unmounted with `AVIATO_DEV_ENDPOINTS=false`.
- **Batches are capped at 200 payments** per request by default.

---

<div align="center">

Built by **Sathwik Perla** for the Razorpay Buildathon 2026.

</div>
