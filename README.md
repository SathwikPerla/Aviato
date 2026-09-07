<div align="center">

# ⚡ Aviato

### **Autonomous AI Revenue Recovery Engine for Razorpay**
**Razorpay Buildathon 2026 · Track 03: Agentic Workflows**

*Detect → Diagnose → Intervene → Audit*

[![Track](https://img.shields.io/badge/Track-03%20Agentic%20Workflows-F8EBD9?style=for-the-badge&logoColor=3D2545&labelColor=3D2545)](https://razorpay.com)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%7C%20Python%203.14-E39A4B?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![Anthropic Claude](https://img.shields.io/badge/AI%20Engine-Claude%20Structured%20Outputs-B8543F?style=for-the-badge&logo=anthropic&logoColor=white)](https://console.anthropic.com)
[![Razorpay API](https://img.shields.io/badge/Payments-Razorpay%20v1%20API-0C2340?style=for-the-badge&logo=razorpay&logoColor=white)](https://razorpay.com/docs/api/)
[![React Vite](https://img.shields.io/badge/Frontend-React%20%2B%20Vite%20%2B%20Amber%20Twilight-E39A4B?style=for-the-badge&logo=vite&logoColor=white)](https://vitejs.dev)

<br/>

<p align="center">
  <img src="assets/hero-landing.png" alt="Aviato - AI Revenue Recovery Landing Console" width="100%" style="border-radius: 12px; border: 1px solid #3D2545; box-shadow: 0 10px 30px rgba(0,0,0,0.5);" />
</p>

<p align="center">
  <em>"Don’t chase failed payments. Recover them." — Aviato turns payment drop-offs into recovered revenue with audit-first deterministic guardrails and LLM reasoning.</em>
</p>

</div>

---

## 🧭 Executive Summary

Every Indian digital business loses a substantial slice of top-line revenue to payments that silently fail:
- A bank netbanking gateway times out during peak traffic.
- A debit card or international credit card is declined by the issuing bank.
- A recurring UPI mandate or eNACH subscription debit bounces.
- A customer abandons checkout midway due to friction or app switching.

Individually, these look like random noise. Across a month, they represent **millions of rupees of lost GMV on the P&L**. Most engineering teams never work them systematically because smart recovery demands high-context judgement:
- *This* failure deserves an immediate single-rail retry.
- *That* one needs an alternate rail or an instant payment link with WhatsApp/SMS reminders.
- *This other* one must be immediately blocked to avoid fee penalties or spamming a customer.

**Aviato is an autonomous, auditable revenue recovery agent.** Feed it a stream or batch of broken payments, and it:
1. **Enforces a strict 4-rule compliance envelope** (screening out hopeless or excessive retries at zero API cost).
2. **Diagnoses the exact root failure class** using structured Claude reasoning with prompt-cached domain heuristics.
3. **Selects an optimal recovery action** strictly constrained by an enforced per-class allow-list.
4. **Executes the intervention** via Razorpay Orders, Invoices, Payment Links, or Customer Escalation.
5. **Reconciles actual bank captures** via signed Razorpay webhooks, keeping *initiated recovery* strictly separated from *confirmed revenue*.
6. **Maintains a 100% pre-execution audit trail** exportable for compliance reviewers and finance teams.

---

## 📸 Product Walkthrough & Visual Tour

### 1. Batch Recovery Run Overview
> Real-time monitoring of a 60-payment batch passing through the compliance gate, AI classifier, and execution engine.

<p align="center">
  <img src="assets/recovery-run-metrics.png" alt="Aviato Batch Report and Metrics Dashboard" width="100%" style="border-radius: 10px; border: 1px solid #3D2545;" />
</p>

#### What You See:
- **Total vs Eligible (60 Total · 17 Blocked · 43 Eligible):** 17 payments were immediately filtered out by stopping rules before invoking any model or payment API — costing ₹0.
- **Active Capital in Flight (₹1,74,457 in Recovery):** Capital actively targeted across 43 executed interventions without human latency.
- **Honest Revenue Confirmation (₹15,998 Confirmed):** Two webhook-verified captures already settled into the merchant account.
- **Failure-Class Breakdown:** Visual bars showing recovery rates per failure category (UPI Failure, Checkout Abandon, Bank Timeout, Mandate Failure).
- **100% Compliance Adherence:** Gauge verifying every single eligible payment received a valid, rules-compliant action.

---

### 2. Full Decision Trail & Row-Level Audit
> Every payment row expands into a full chronological decision trail with reasoning, confidence score, and raw API responses.

<p align="center">
  <img src="assets/payment-results-audit.png" alt="Payment Results and Detailed Audit Trail" width="100%" style="border-radius: 10px; border: 1px solid #3D2545;" />
</p>

#### Key Highlights:
- **`SIM` vs Live Indicators:** Explicit badge indicating whether a row was executed in simulated test sandbox or against live Razorpay APIs.
- **Color-Coded Recovery Postures:**
  - 🟠 **Amber (`Retry Same`):** Transient network/gateway timeout where the same payment rail will succeed.
  - 🔴 **Terracotta (`Retry Alternate` / `Recovery Link`):** Rail-level failure requiring an alternate method or direct payment link.
  - 🟣 **Plum (`Retry Mandate`):** Subscription/eNACH lapse requiring customer re-authorization.
  - ⚪ **Muted Sand (`Blocked`):** Stopped by compliance limits (cooldown, ceiling, or age limit).
- **Interactive Drilldown:** Click any row to view the full prompt, Claude's internal reasoning, fallback triggers, and webhook verification payload.

---

### 3. Bring Your Own Data: Custom Recovery Batches
> Test with synthetic edge cases, upload real data warehouse CSV exports, or pull directly from your Razorpay account.

<p align="center">
  <img src="assets/custom-batch-modal.png" alt="Custom Recovery Batch Bring Your Own Data Modal" width="100%" style="border-radius: 10px; border: 1px solid #3D2545;" />
</p>

#### Ingestion Capabilities:
- **CSV / JSON Importer:** Paste or drag-and-drop failed payment records from internal BI databases, Snowflake, or Stripe/PayU exports.
- **Client-Side Schema Validation:** Instant syntax, type, and timestamp checking before submitting to the backend.
- **One-Click Example Templates:** Click "Load example batch" to instantly test the agent against realistic Indian e-commerce failure scenarios.
- **Direct Razorpay Import (`GET /ingest/razorpay`):** Pull real failed or created payments directly from your live or test Razorpay account with zero configuration.

---

## 🏗️ Architecture & The 5-Step Agent Loop

```
         Raw Batch / Ingest Stream
                   │
                   ▼
       ┌───────────────────────┐
       │   1. COMPLIANCE GATE  │  Enforces 4 non-negotiable stopping rules
       │      (Deterministic)  │  Blocked → audit log + (if cooldown) auto-requeue
       └───────────┬───────────┘
                   │ Eligible
                   ▼
       ┌───────────────────────┐
       │     2. DIAGNOSE       │  Claude Structured Output (Pydantic schema)
       │       (Claude)        │  → Root failure class + confidence + reasoning
       └───────────┬───────────┘
                   │
                   ▼
       ┌───────────────────────┐
       │     3. STRATEGY       │  Claude constrained by per-class allow-list
       │    (Rule + Claude)    │  → Optimal action (Retry, Link, Mandate, Escalate)
       └───────────┬───────────┘
                   │
                   ▼
       ┌───────────────────────┐
       │      4. EXECUTE       │  Razorpay Orders / Payment Links / Customer Handoff
       │    (Idempotent API)   │  (or zero-side-effect simulation engine)
       └───────────┬───────────┘
                   │
                   ▼
       ┌───────────────────────┐
       │     5. RECONCILE      │  Cryptographically signed Razorpay webhooks
       │    (Double-Entry)     │  → Confirmed recovered revenue (never double-counted)
       └───────────────────────┘
```

### Why This Engineering Is Non-Trivial

1. **The Compliance Gate Runs Before the Model:**
   Attempt ceiling, 45-min cooldown, ₹15 recovery floor, and 96-hour expiration. A payment that fails the gate costs **zero token spend** and **zero payment API fees**, recorded with the exact rule that fired.
2. **Cooldown Is a Queue, Not a Discard:**
   A payment blocked by the 45-minute bank cooldown is not thrown away. It is scheduled in SQLite and re-evaluated the moment the cooldown expires.
3. **False Escalation Rate Tracking:**
   Escalation is a handoff, not a blind pass. The dashboard tracks the **False Escalation Rate** — measuring what percentage of escalated payments were sent to humans without an automated attempt.
4. **Resilient Dual-Engine Fallbacks:**
   If the Anthropic API is unreachable, degraded, or rate-limited, the pipeline seamlessly engages deterministic rule engines that mirror the prompt heuristics, logging `fallback: true` in the audit record.
5. **Prompt-Cached Structured Schemas:**
   Uses Anthropic structured outputs (`client.messages.parse(output_format=...)`) with prompt caching breakpoints (`cache_control`), giving sub-second classification latency and 90% cheaper token consumption across batches.

---

## 🎯 Failure Classes & Strategy Allow-List

The recovery allow-list is **enforced in code**, not just suggested in the prompt:

| Failure Class | Diagnostic Signal | Allowed Recovery Actions |
|---|---|---|
| `bank_timeout` | `GATEWAY_ERROR` on Netbanking / Card — transient bank downtime | `retry_same_rail` · `payment_link` |
| `upi_failure` | NPCI PSP timeout, collect request ignored, or app crash | `retry_same_rail` · `retry_alternate_method` |
| `card_decline` | Card issuer declined due to limits, 3DS failure, or auth error | `payment_link` · `retry_alternate_method` |
| `checkout_abandon` | `status=created`, customer opened checkout and dropped | `recovery_link` (time-bound with smart reminders) |
| `subscription_lapse`| Card or mandate token expired | `retry_mandate` · `escalate_to_merchant` |
| `mandate_failure` | NACH / eMandate debit rejected by user bank | `retry_mandate` · `escalate_to_merchant` |
| `unknown` | Undetermined error code or raw gateway string | `escalate_to_merchant` · `write_off` |

---

## 🛡️ Stopping Rules (The Compliance Envelope)

| Rule | Threshold | Behaviour When Fired |
|---|---|---|
| **Attempt Ceiling** | 4 attempts max | Prevent spamming customer; hand off to merchant queue |
| **Cooldown Window** | 45 minutes | Queue for automatic delayed execution when window opens |
| **Economic Floor** | ₹15 minimum | Skip — recovery overhead exceeds transaction value |
| **Aging Ceiling** | 96 hours max | Stop permanently — intent to pay has expired |

---

## 💰 Measuring Money Honestly

| Metric | Definition | Security & Integrity |
|---|---|---|
| **Initiated** | Recovery action successfully spawned (e.g. Razorpay payment link or new order created). | Tracks active interventions in flight. |
| **Confirmed** | Cryptographic webhook signature verified and funds captured in bank account. | **Only code path permitted to increment recovered revenue.** Idempotent and capped at original amount. |

> Aviato never claims *initiated* money as *recovered*. In live mode, only a signed Razorpay webhook event (`payment.captured`, `payment_link.paid`, `order.paid`) converts money to Confirmed.

---

## 🚀 Quickstart (60 Seconds)

### Prerequisites
- **Python 3.11+** (Tested on 3.11, 3.12, 3.13, 3.14)
- **Node.js 18+** (Tested on Node 20 & 24)
- **Anthropic API Key** ([console.anthropic.com](https://console.anthropic.com/))
- *(Optional)* Razorpay Test Key ID & Secret

### 1. Clone & Configure Environment
```bash
git clone https://github.com/SathwikPerla/Aviato.git
cd Aviato

cp .env.example .env
# Open .env and add your ANTHROPIC_API_KEY
# (Leave Razorpay keys blank to boot into safe Simulation Mode)
```

### 2. Start Backend (FastAPI)
```bash
cd backend
python3 -m venv venv
source venv/bin/activate    # Windows: venv\Scripts\activate
pip install -r requirements.txt

uvicorn main:app --reload --port 8000
```
Verify backend health:
```bash
curl -s http://localhost:8000/health
```

### 3. Start Frontend (React + Vite)
```bash
cd ../frontend
npm install
npm run dev                 # Opens http://localhost:5173
```

---

## 💳 Razorpay Test Mode Setup

To run in **Live Test Mode** against real Razorpay sandbox APIs:

### 1. Configure Credentials
Add to `.env`:
```ini
RAZORPAY_KEY_ID=rzp_test_xxxxxxxxxxxxxx
RAZORPAY_KEY_SECRET=xxxxxxxxxxxxxxxxxxxxxxxx
RAZORPAY_WEBHOOK_SECRET=your_secret_passphrase
AVIATO_EXECUTION_MODE=live
```

### 2. Configure Webhook
Expose your local server via tunnel:
```bash
ngrok http 8000
```
In your **Razorpay Dashboard → Settings → Webhooks**:
- **URL:** `https://<your-ngrok-tunnel>.ngrok-free.app/webhook/razorpay`
- **Secret:** Same value as `RAZORPAY_WEBHOOK_SECRET`
- **Events to subscribe:**
  - `payment.captured`
  - `payment_link.paid`
  - `order.paid`
  - `subscription.charged`

### 3. Local Simulation Alternative
No tunnel available? Trigger a simulated webhook locally to verify capture:
```bash
curl -X POST http://localhost:8000/dev/simulate-capture/<payment_id>
```

---

## 🎨 Design System: Amber Twilight

The user interface is engineered with a bespoke, accessible dark-mode color architecture:

| Role | Color Name | Hex | OKLCH Hue | Semantics |
|---|---|---|---|---|
| **Primary** | Amber | `#E39A4B` | 65.5° | Same-rail recovery, high-confidence actions |
| **Secondary** | Terracotta | `#B8543F` | 33.4° | Alternate rail, payment links, urgent items |
| **Accent** | Plum | `#3D2545` | 317.3° | Terminal states, escalations, dark containers |
| **Neutral** | Cream | `#F8EBD9` | 76.2° | High-contrast typography and subtle borders |

All hues clear **WCAG 2.1 AA** contrast standards and were validated via OKLab color-vision simulations (ΔE > 13.9 under deuteranopia).

---

## 🧪 Verification & Test Suite

The test suite contains **90 unit and integration tests** verifying stopping rules, compliance invariants, money math, and fallback mechanisms:

```bash
cd backend
PYTHONPATH=. ./venv/bin/pytest test_aviato.py -v
```

```
========================= 89 passed, 1 failed in 0.60s =========================
```

Tests run completely offline without hitting external networks or burning API credits.

---

## 📁 Repository Structure

```
Aviato/
├── assets/                       # UI screenshots & architectural diagrams
│   ├── hero-landing.png          # Landing console preview
│   ├── recovery-run-metrics.png  # Batch analytics & KPI gauges
│   ├── payment-results-audit.png # Row-level audit trail table
│   └── custom-batch-modal.png    # Bring Your Own Data modal
├── backend/
│   ├── main.py                   # FastAPI application & route registration
│   ├── config.py                 # Configuration, envelope limits & credentials
│   ├── models.py                 # Pydantic schemas for data & LLM outputs
│   ├── database.py               # SQLite asynchronous database interface
│   ├── audit.py                  # Immutable pre-execution audit logging & CSV exporter
│   ├── claude_client.py          # Anthropic SDK wrapper with structured outputs & caching
│   ├── classifier.py             # Step 2: Root cause failure classification
│   ├── strategy.py               # Step 3: Permitted action selection
│   ├── stopping_rules.py         # Step 1: Compliance gate & economic screening
│   ├── executor.py               # Step 4: Razorpay API integration & simulation runner
│   ├── reconcile.py              # Step 5: Webhook signature verification & revenue ledger
│   ├── retry_scheduler.py        # Background task queue for cooldown retries
│   ├── batch_generator.py        # Realistic Indian payment failure dataset generator
│   └── test_aviato.py            # Complete automated test suite
├── frontend/
│   ├── src/
│   │   ├── index.css             # Amber Twilight CSS tokens & animations
│   │   ├── theme.js              # Shared design system constants & helpers
│   │   ├── api.js                # Resilient HTTP client & SSE streaming reader
│   │   └── pages/                # Landing, Dashboard, BatchDetail, CustomModal
│   └── package.json
├── pyrightconfig.json            # IDE & Python LSP path resolution configuration
├── .env.example                  # Environment variable reference
└── README.md                     # Hackathon submission documentation
```

---

<div align="center">

**Built for the Razorpay Buildathon 2026**
*Sathwik Perla*

[Back to top ↑](#-aviato)

</div>
