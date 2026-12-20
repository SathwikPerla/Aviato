<div align="center">

# Aviato

### Failed-payment recovery for Razorpay merchants, with a control group that shows whether it worked

*Detect → Diagnose → Intervene → Measure*

<img src="assets/hero-landing.png" alt="Aviato landing page" width="100%" />

</div>

---

## What it does

A merchant hands Aviato a batch of failed payments: card declines, UPI timeouts, abandoned checkouts, failed mandate debits. For each one it:

1. **Checks the stopping rules** (too many tries, too recent, too small, too old) before any work is done.
2. **Reads Razorpay's own failure reason** (`error_reason`, `error_source`, `error_step`) with a rule table of 98 reasons, and works out what has to happen before the money can arrive: a temporary glitch, a customer typo, a method that cannot pay, a merchant-side setting, a mandate problem, a payment that is still pending. **Claude is used only for the payments the rules cannot read.**
3. **Picks an action with a fixed policy**: a Razorpay payment link emailed to the customer, or a hand-off to the merchant when messaging the customer cannot help.
4. **Checks whether the action may happen now**: is the order already paid, is it night, has this customer already been emailed today, is it an NPCI AutoPay peak hour. If it is too early, the payment is deferred, not dropped; if it is already paid, nothing is sent.
5. **Holds back 20% of payments as a control group**, contacting nobody in it, so the dashboard can show how many *more* customers paid because Aviato contacted them.
6. **Counts money as recovered only when a signed Razorpay webhook confirms the capture.** Every decision is written to an audit trail before the action runs.

<img src="assets/recovery-console.png" alt="Recovery console: lift vs control group, diagnosis, merchant note, customer emails" width="100%" />

---

## The parts that matter

### 1. Did it actually help? (control group)

Some customers come back and pay on their own. A tool that counts every payment after its message as "recovered" takes credit for those.

- Each payment is assigned to *contacted* or *left alone* by a hash of its id (stable, not random per run).
- The split happens **after** the shared checks (already paid, quiet hours, contact cap, NPCI hours), so both groups are filtered the same way.
- A payment counts as paid in either group only on a Razorpay-confirmed capture of the original order or Aviato's link.
- The dashboard shows both payment rates, the difference, and a **95% Newcombe interval**. The verdict is "helped" only when the whole interval is above zero, and only once each group has at least 30 payments. (`backend/holdout.py`, checked against the worked example in Newcombe 1998.)
- **Extra money from Aviato** = the lift times the amount it chased, not the total collected.

**In simulation mode the payment outcomes come from assumed rates, so the lift there demonstrates the measurement, not a result.** The dashboard labels it "simulated". Only live mode measures anything.

### 2. Rules first, AI where rules cannot help

`backend/reason_table.py` maps 98 Razorpay `error_reason` values to the fix they need, following Razorpay's guidance to branch on the reason, not the description. On a mandate rail the rail decides first: `insufficient_funds` on NACH means "debit again later", not "switch method". `mandate_creation_*` failures mean there is no debit to retry at all.

Claude (structured output, validated by Pydantic) is used for:
- payments whose reason the rules cannot read,
- the customer email in **English, Hindi or Telugu** (the code inserts the amount and link; a draft containing a URL or an amount is rejected and the template is used),
- the **weekly note for the shop owner** ("SBI caused 20 of 32 temporary bank glitches"). Every number in Claude's note must appear in the underlying data or the template is used instead.

If Claude is not configured or unavailable, everything still runs on rules and templates.

### 3. Safe outreach

| Check | Rule | Source |
|---|---|---|
| Already paid | Live lookup of the original order before sending a link; if the customer pays the original order later, Aviato cancels its open link | Razorpay `GET /orders/{id}/payments`, `POST /payment_links/{id}/cancel` |
| Still pending | `payment_pending`, `collect_request_pending`, `payment_pending_approval` are not contacted (risk of a double payment) | Razorpay error reasons |
| Quiet hours | No customer emails 21:00–09:00 IST (configurable) | — |
| Contact cap | At most one email per customer per 24 h, also across concurrent workers in one batch | — |
| NPCI AutoPay | No mandate recovery 10:00–13:00 or 17:00–21:30 IST; at most 1 attempt + 3 retries | NPCI UPI circular, in force 1 Aug 2025 |

The NPCI rules strictly cover UPI AutoPay; Aviato applies them to every mandate rail to be safe, and says so in its audit text. Aviato does not issue mandate debits itself; for mandates the link is a fallback, not Razorpay's native recurring retry.

### 4. Money you can trust

- **Initiated** (a link was created) and **confirmed** (a capture webhook arrived) are separate numbers everywhere.
- `payment.authorized` is not counted as captured money.
- A webhook amount is capped at what was put into recovery; a duplicate webhook cannot count twice.
- Held-out customers who paid on their own are never counted as Aviato's money.

<img src="assets/batch-report.png" alt="Batch report with per-payment diagnosis, decider and status" width="100%" />

---

## Architecture

```
batch ─▶ stopping rules ─▶ diagnose ─▶ policy ─▶ already paid? / timing ─▶ split ─┬─▶ link + email ─▶ webhook ─▶ confirmed
         (stopping_rules)  (reason_table,  (strategy)  (executor,                  │   (executor,      (reconcile)
                            classifier)                  outreach_rules)           │    messaging)
                                                                                   └─▶ held out (no contact) ─▶ webhook ─▶ paid on own
every step ─▶ audit_log (SQLite, written before the action)
```

| File | Job |
|---|---|
| `backend/stopping_rules.py` | The compliance gate |
| `backend/reason_table.py` | 98 Razorpay reasons → fix category |
| `backend/classifier.py` | Rules first, Claude only for unclear payments |
| `backend/strategy.py` | Fixed recovery policy inside a per-class allow-list |
| `backend/outreach_rules.py` | Quiet hours, contact cap, NPCI AutoPay windows |
| `backend/executor.py` | Razorpay payment links (live) or deterministic simulation |
| `backend/messaging.py` | Email in en/hi/te via Gmail SMTP, outbox table |
| `backend/holdout.py` | Control group and the lift report |
| `backend/insights.py` | Weekly merchant note |
| `backend/reconcile.py` | Webhook → confirmed money, link cancellation |
| `backend/retry_scheduler.py` | Deferred payments re-run when their time comes |

---

## Run it

**Needs:** Python 3.11+, Node 20.19+ (Vite 8). Claude, Razorpay and email are all optional.

```bash
git clone https://github.com/SathwikPerla/Aviato.git && cd Aviato
cp .env.example .env            # fill in only what you want to use

cd backend && python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000

cd ../frontend && npm install && npm run dev   # http://localhost:5173  (#dashboard opens the console)
```

With nothing configured it runs in **simulation mode**: synthetic batches, no network calls, outcomes from documented assumed rates.

### Live mode (Razorpay test keys)

```ini
RAZORPAY_KEY_ID=rzp_test_...
RAZORPAY_KEY_SECRET=...
RAZORPAY_WEBHOOK_SECRET=...      # any secret; the same value goes into the Razorpay webhook form
AVIATO_EXECUTION_MODE=live
```

Expose the backend (`ngrok http 8000`) and add a webhook in the Razorpay dashboard pointing at `https://<tunnel>/webhook/razorpay` with `payment.captured`, `payment_link.paid` and `order.paid`. Razorpay test mode allows 30 payment links per account, so Aviato caps live links per batch (`AVIATO_LIVE_LINK_MAX_PER_BATCH`, default 10).

### Email (Gmail app password)

```ini
SMTP_USER=you@gmail.com
SMTP_APP_PASSWORD=...            # Google account → Security → App passwords
TEST_CUSTOMER_EMAIL=you@gmail.com
```

**Every email goes only to `TEST_CUSTOMER_EMAIL`**, whatever the payment's customer address is. Without these settings, emails are written to the outbox as drafts and nothing is sent.

### Other settings

| Variable | Default | |
|---|---|---|
| `AVIATO_HOLDOUT_PERCENT` | `20` | Share held out as the control group (max 50) |
| `AVIATO_QUIET_HOURS` | `21-9` | IST hours with no emails; `off` to disable for a night demo |
| `AVIATO_EMAIL_MAX_PER_BATCH` | `3` | Real emails per batch; the rest are drafts |
| `AVIATO_AI_MESSAGES` | `true` | Let Claude write the email text (template otherwise) |

---

## Tests

```bash
cd backend && PYTHONPATH=. ./venv/bin/python -m pytest -q
```

253 tests, all offline (no Razorpay, Claude or SMTP calls). They cover the reason table, mandate routing, the policy allow-list, timing rules, the control-group split and interval, message safety, webhook reconciliation, link cancellation, deferred re-runs and the metric definitions.

---

## Limits, stated plainly

- Simulation numbers are not results. Run live with real traffic to measure lift.
- A customer who pays through a brand-new order (not the original one or Aviato's link) is not seen, in either group.
- Refreshing the dashboard verdict again and again is repeated testing; treat one look per period as the real one.
- Mandate recovery is a payment link, not a native recurring debit, and there is no RBI pre-debit notification flow.
- Sending email to real customers would need opt-out and sender identification; SMS would need DLT template registration.

---

<div align="center">

Built for the Razorpay Buildathon 2026 · *Sathwik Perla*

</div>
