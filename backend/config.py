"""Runtime configuration for the Aviato recovery agent.

Everything the agent needs to know about *how* it is allowed to behave lives
here: which model reasons, whether execution is allowed to touch the live
Razorpay API, and the compliance envelope the stopping rules enforce.

The defaults are deliberately conservative — with no credentials configured
Aviato boots into simulation mode and never makes an outbound payment call.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

# Load backend/.env first (if present), then fall back to a repo-root .env so
# a single top-level file can drive both the API and any scripts.
_HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(_HERE, ".env"))
load_dotenv(os.path.join(os.path.dirname(_HERE), ".env"))

VERSION = "1.0.0"
SERVICE = "aviato"


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


# ─────────────────────────── Credentials ───────────────────────────

ANTHROPIC_API_KEY = _env("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = _env("ANTHROPIC_MODEL", "claude-opus-5")

RAZORPAY_KEY_ID = _env("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = _env("RAZORPAY_KEY_SECRET")
RAZORPAY_WEBHOOK_SECRET = _env("RAZORPAY_WEBHOOK_SECRET")

# Placeholder values ship in .env.example; treat them as "not configured" so a
# half-filled env file can never be mistaken for real credentials.
_PLACEHOLDERS = (
    "",
    "your_secret_here",
    "your_key_here",
    "rzp_test_xxxxxxxxxxxx",
    "rzp_test_...",
    "...",
    "changeme",
    "sk-ant-your-key-here",  # the .env.example placeholder
)


def _looks_real(value: str) -> bool:
    return value.lower() not in _PLACEHOLDERS


RAZORPAY_CONFIGURED = (
    _looks_real(RAZORPAY_KEY_ID)
    and _looks_real(RAZORPAY_KEY_SECRET)
    and RAZORPAY_KEY_ID.startswith("rzp_")
)

ANTHROPIC_CONFIGURED = _looks_real(ANTHROPIC_API_KEY) and ANTHROPIC_API_KEY.startswith(
    "sk-ant-"
)


# ───────────────────────── Execution mode ──────────────────────────
#
# simulation — recovery actions are modelled deterministically in-process and
#              nothing leaves the machine. Safe for demos, CI and load tests.
# live       — recovery actions create real objects via the Razorpay API.
# auto       — live when Razorpay credentials are present, else simulation.

_MODE_RAW = _env("AVIATO_EXECUTION_MODE", "auto").lower()
if _MODE_RAW not in {"auto", "simulation", "live"}:
    _MODE_RAW = "auto"

if _MODE_RAW == "auto":
    EXECUTION_MODE = "live" if RAZORPAY_CONFIGURED else "simulation"
else:
    EXECUTION_MODE = _MODE_RAW

#: Set when the operator explicitly asked for `live` — startup refuses to
#: continue in that case if credentials are missing, rather than silently
#: downgrading and reporting fake recoveries.
LIVE_REQUESTED_EXPLICITLY = _MODE_RAW == "live"

IS_SIMULATION = EXECUTION_MODE == "simulation"


# ──────────────────────── Compliance envelope ──────────────────────


@dataclass(frozen=True)
class StoppingRules:
    """Hard limits the agent may never exceed. Surfaced at GET /config."""

    max_retries: int = 4
    cooldown_minutes: int = 45
    min_amount_paise: int = 1500  # ₹15 recovery floor
    max_age_hours: int = 96
    max_batch_size: int = 200

    def as_dict(self) -> dict:
        return {
            "max_retries": self.max_retries,
            "cooldown_minutes": self.cooldown_minutes,
            "min_amount_paise": self.min_amount_paise,
            "max_age_hours": self.max_age_hours,
            "max_batch_size": self.max_batch_size,
        }


STOPPING_RULES = StoppingRules(
    max_retries=_env_int("AVIATO_MAX_RETRIES", 4),
    cooldown_minutes=_env_int("AVIATO_COOLDOWN_MINUTES", 45),
    min_amount_paise=_env_int("AVIATO_MIN_AMOUNT_PAISE", 1500),
    max_age_hours=_env_int("AVIATO_MAX_AGE_HOURS", 96),
    max_batch_size=_env_int("AVIATO_MAX_BATCH_SIZE", 200),
)


# ────────────────────────── Agent tuning ───────────────────────────

#: How many payments the agent reasons about at once. Per-payment event order
#: is always preserved; raising this interleaves *different* payments.
#: Each payment costs two sequential model calls, so wall-clock for a batch is
#: roughly `ceil(size / concurrency) * 2 * per-call-latency`. At 8, a
#: 60-payment batch lands in about four minutes.
LLM_CONCURRENCY = max(1, _env_int("AVIATO_LLM_CONCURRENCY", 8))

#: Per-model-call ceiling, seconds.
LLM_TIMEOUT_SECONDS = _env_int("AVIATO_LLM_TIMEOUT_SECONDS", 60)

#: Retries for a failed model call (on top of the SDK's own retries).
LLM_MAX_ATTEMPTS = max(1, _env_int("AVIATO_LLM_MAX_ATTEMPTS", 3))

#: Razorpay HTTP timeout, seconds.
RAZORPAY_TIMEOUT_SECONDS = _env_int("AVIATO_RAZORPAY_TIMEOUT_SECONDS", 15)

#: How often the cooldown-retry scheduler wakes up, seconds.
SCHEDULER_POLL_SECONDS = max(5, _env_int("AVIATO_SCHEDULER_POLL_SECONDS", 60))

#: Set false to run the API without the background retry scheduler.
SCHEDULER_ENABLED = _env_bool("AVIATO_SCHEDULER_ENABLED", True)

#: Dev-only endpoints (/dev/*) are mounted only when this is true.
DEV_ENDPOINTS_ENABLED = _env_bool("AVIATO_DEV_ENDPOINTS", True)


# ───────────────────────────── CORS ────────────────────────────────

_CORS_RAW = _env("AVIATO_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
CORS_ORIGINS = [o.strip() for o in _CORS_RAW.split(",") if o.strip()]
#: Only ever wide-open when an operator asks for it by name.
CORS_ALLOW_ALL = CORS_ORIGINS == ["*"]


# ─────────────────────────── Database ──────────────────────────────

DB_PATH = _env("AVIATO_DB_PATH", os.path.join(_HERE, "aviato.db"))


def public_config() -> dict:
    """Non-secret configuration, safe to serve to the dashboard."""
    return {
        "service": SERVICE,
        "version": VERSION,
        "execution_mode": EXECUTION_MODE,
        "model": ANTHROPIC_MODEL,
        "razorpay_configured": RAZORPAY_CONFIGURED,
        "anthropic_configured": ANTHROPIC_CONFIGURED,
        "webhook_verification": bool(RAZORPAY_WEBHOOK_SECRET),
        "llm_concurrency": LLM_CONCURRENCY,
        "scheduler_enabled": SCHEDULER_ENABLED,
        "stopping_rules": STOPPING_RULES.as_dict(),
    }
