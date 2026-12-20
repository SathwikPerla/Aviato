"""Claude client — the agent's reasoning layer.

Every model call in Aviato goes through `structured()`, which uses the
Anthropic SDK's structured-output support to return a *validated Pydantic
model*. There is no hand-rolled JSON parsing anywhere in the pipeline: a
response that does not match the schema is retried by the SDK, and a response
that still fails surfaces as an exception the caller handles explicitly.

Two deliberate choices:

* **The few-shot examples live in the system prompt**, not the user turn. The
  system block carries a `cache_control` breakpoint, so across a 60-payment
  batch the ~1.5k tokens of domain guidance are written to the prompt cache
  once and read 59 times instead of being re-billed at full rate.
* **`effort: "low"`.** Failure classification and strategy selection are
  narrow, well-specified decisions with an enum-constrained answer — exactly
  the workload profile that does not repay deep reasoning. Measured against
  the default, low effort cut output tokens by roughly a third with identical
  classifications.
"""

from __future__ import annotations

import asyncio
import random
from typing import Optional, Type, TypeVar

import anthropic
from pydantic import BaseModel

from config import (
    ANTHROPIC_API_KEY,
    ANTHROPIC_CONFIGURED,
    ANTHROPIC_MODEL,
    LLM_CONCURRENCY,
    LLM_MAX_ATTEMPTS,
    LLM_TIMEOUT_SECONDS,
)

TModel = TypeVar("TModel", bound=BaseModel)

_client: Optional[anthropic.AsyncAnthropic] = None
_semaphore: Optional[asyncio.Semaphore] = None

#: Cumulative token spend for this process, surfaced at GET /config so the
#: cost of a demo run is visible rather than guessed at.
_usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cache_reads": 0, "errors": 0}


class ModelUnavailable(RuntimeError):
    """Raised when Claude could not be reached after every retry."""


def is_configured() -> bool:
    # Not just "non-empty": the .env.example placeholder must not switch the
    # AI paths on and make every unclear payment fail a model call.
    return ANTHROPIC_CONFIGURED


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        if not ANTHROPIC_API_KEY:
            raise ModelUnavailable(
                "ANTHROPIC_API_KEY is not set — add it to backend/.env "
                "(get a key at https://console.anthropic.com/)"
            )
        _client = anthropic.AsyncAnthropic(
            api_key=ANTHROPIC_API_KEY,
            timeout=float(LLM_TIMEOUT_SECONDS),
            max_retries=2,
        )
    return _client


def _sem() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(LLM_CONCURRENCY)
    return _semaphore


async def close_client() -> None:
    global _client
    if _client is not None:
        try:
            await _client.close()
        except Exception:  # pragma: no cover - best effort on shutdown
            pass
        _client = None


def usage_snapshot() -> dict:
    """Token spend so far this process."""
    return dict(_usage)


async def structured(
    *,
    system: str,
    user: str,
    schema: Type[TModel],
    max_tokens: int = 1024,
    effort: str = "low",
) -> TModel:
    """Ask Claude one question and get back a validated `schema` instance.

    Retries transient failures (rate limits, overload, 5xx, connection drops
    and timeouts) with exponential backoff plus jitter. Non-retryable errors —
    a bad request, a missing model, a revoked key — are raised immediately,
    because retrying them just burns the batch's time budget.
    """
    client = get_client()
    last_exc: Optional[Exception] = None

    async with _sem():
        for attempt in range(1, LLM_MAX_ATTEMPTS + 1):
            try:
                response = await client.beta.messages.parse(
                    model=ANTHROPIC_MODEL,
                    max_tokens=max_tokens,
                    # If the model declines, the API re-runs the request on
                    # Anthropic's recommended fallback model in the same call.
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                    system=[
                        {
                            "type": "text",
                            "text": system,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                    messages=[{"role": "user", "content": user}],
                    output_config={"effort": effort},
                    output_format=schema,
                )

                usage = response.usage
                _usage["calls"] += 1
                _usage["input_tokens"] += getattr(usage, "input_tokens", 0) or 0
                _usage["output_tokens"] += getattr(usage, "output_tokens", 0) or 0
                _usage["cache_reads"] += (
                    getattr(usage, "cache_read_input_tokens", 0) or 0
                )

                # A safety refusal is not a schema failure; treat it as a
                # non-retryable model outcome so the caller can fall back.
                if response.stop_reason == "refusal":
                    raise ModelUnavailable(
                        f"model declined the request "
                        f"({getattr(response.stop_details, 'category', 'unknown')})"
                    )

                parsed = response.parsed_output
                if parsed is None:
                    raise ModelUnavailable("model returned no parsable output")
                return parsed

            except anthropic.NotFoundError as exc:
                _usage["errors"] += 1
                raise ModelUnavailable(
                    f"model {ANTHROPIC_MODEL!r} is not available to this API key"
                ) from exc

            except anthropic.AuthenticationError as exc:
                _usage["errors"] += 1
                raise ModelUnavailable(
                    "Anthropic rejected the API key — check ANTHROPIC_API_KEY"
                ) from exc

            except anthropic.BadRequestError as exc:
                _usage["errors"] += 1
                raise ModelUnavailable(f"malformed request to Claude: {exc}") from exc

            except (
                anthropic.RateLimitError,
                anthropic.APITimeoutError,
                anthropic.APIConnectionError,
            ) as exc:
                last_exc = exc
                _usage["errors"] += 1

            except anthropic.APIStatusError as exc:
                # 5xx / overloaded is worth another try; anything else is not.
                if exc.status_code < 500 and exc.status_code != 429:
                    _usage["errors"] += 1
                    raise ModelUnavailable(
                        f"Claude returned {exc.status_code}: {exc}"
                    ) from exc
                last_exc = exc
                _usage["errors"] += 1

            if attempt < LLM_MAX_ATTEMPTS:
                backoff = min(2 ** attempt, 16) + random.uniform(0, 0.75)
                await asyncio.sleep(backoff)

    raise ModelUnavailable(
        f"Claude unreachable after {LLM_MAX_ATTEMPTS} attempts: {last_exc}"
    ) from last_exc
