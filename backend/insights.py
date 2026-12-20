"""The merchant's weekly failure report.

Two layers, kept apart on purpose:

* **Facts** (`build_facts`): plain SQL over the last N days. Which Razorpay
  reasons cost the most money, which failures the merchant can fix in their
  own settings (no customer contact will ever recover those), whether one
  bank is behind most of the temporary outages, and how each payment was
  diagnosed. Deterministic and always available.
* **Note** (`write_note`): Claude turns the facts into a short note a shop
  owner can act on. It may only use numbers that appear in the facts; a note
  containing any other number is rejected and the built-in summary is shown
  instead, so the model cannot invent a figure.
"""

from __future__ import annotations

import json
import re
from typing import List

from pydantic import BaseModel, ConfigDict, Field

from claude_client import ModelUnavailable, is_configured, structured
from database import fetch_all
from reason_table import FIX_LABELS

#: A bank is flagged when it accounts for at least this share of the
#: temporary-glitch failures, with at least `BANK_MIN_COUNT` of them.
BANK_SHARE_FLAG = 0.4
BANK_MIN_COUNT = 5


def inr_text(rupees: int) -> str:
    """Indian digit grouping: 184155 -> '1,84,155'."""
    s = str(int(rupees))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups) + "," + tail


def _rupees(paise: int) -> int:
    return int(round((paise or 0) / 100))


async def build_facts(days: int = 7) -> dict:
    window = f"-{int(days)} days"
    # One row per payment (its latest), so a payment worked in two batches
    # is not counted, or its rupees added, twice.
    base = """FROM recovery_results
              WHERE id IN (SELECT MAX(id) FROM recovery_results
                            WHERE timestamp >= strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)
                              AND strategy != 'blocked'
                            GROUP BY payment_id)"""

    totals = (await fetch_all(
        f"""SELECT COUNT(*) AS payments, SUM(original_amount) AS at_stake {base}""",
        (window,),
    ) or [{}])[0]

    by_fix = await fetch_all(
        f"""SELECT COALESCE(fix_category, 'unclear') AS fix, COUNT(*) AS n,
                   SUM(original_amount) AS amount
            {base} GROUP BY fix ORDER BY amount DESC""",
        (window,),
    )
    top_reasons = await fetch_all(
        f"""SELECT error_reason AS reason, COUNT(*) AS n, SUM(original_amount) AS amount
            {base} AND error_reason IS NOT NULL
            GROUP BY error_reason ORDER BY amount DESC LIMIT 5""",
        (window,),
    )
    merchant_fixable = await fetch_all(
        f"""SELECT COALESCE(error_reason, 'unknown') AS reason, COUNT(*) AS n,
                   SUM(original_amount) AS amount
            {base} AND fix_category = 'merchant_setup'
            GROUP BY reason ORDER BY amount DESC""",
        (window,),
    )
    glitch_banks = await fetch_all(
        f"""SELECT bank, COUNT(*) AS n {base}
              AND fix_category = 'temporary_glitch' AND bank IS NOT NULL
            GROUP BY bank ORDER BY n DESC""",
        (window,),
    )
    diagnosis = await fetch_all(
        f"""SELECT COALESCE(diagnosed_by, 'rules') AS by, COUNT(*) AS n
            {base} GROUP BY by""",
        (window,),
    )

    glitch_total = sum(r["n"] for r in glitch_banks)
    flagged_bank = None
    if glitch_banks and glitch_total:
        top = glitch_banks[0]
        if top["n"] >= BANK_MIN_COUNT and top["n"] / glitch_total >= BANK_SHARE_FLAG:
            flagged_bank = {
                "bank": top["bank"],
                "glitches": top["n"],
                "of_all_glitches": glitch_total,
                "share_percent": int(round(top["n"] / glitch_total * 100)),
            }

    return {
        "days": days,
        "payments": totals.get("payments") or 0,
        "at_stake_rupees": _rupees(totals.get("at_stake") or 0),
        "by_fix": [
            {
                "fix": r["fix"],
                "label": FIX_LABELS.get(r["fix"], r["fix"]),
                "payments": r["n"],
                "rupees": _rupees(r["amount"]),
            }
            for r in by_fix
        ],
        "top_reasons": [
            {"reason": r["reason"], "payments": r["n"], "rupees": _rupees(r["amount"])}
            for r in top_reasons
        ],
        "merchant_fixable": [
            {"reason": r["reason"], "payments": r["n"], "rupees": _rupees(r["amount"])}
            for r in merchant_fixable
        ],
        "flagged_bank": flagged_bank,
        "diagnosed_by": {r["by"]: r["n"] for r in diagnosis},
    }


def template_note(facts: dict) -> dict:
    """The built-in summary: always correct, never creative."""
    points: List[str] = []
    actions: List[str] = []
    if not facts["payments"]:
        return {
            "headline": f"No failed payments in the last {facts['days']} days.",
            "points": [],
            "actions": [],
            "written_by": "template",
        }

    for item in facts["by_fix"][:3]:
        points.append(f"{item['label']}: {item['payments']} payments, ₹{inr_text(item['rupees'])}.")
    if facts["flagged_bank"]:
        b = facts["flagged_bank"]
        points.append(
            f"{b['bank']} caused {b['glitches']} of {b['of_all_glitches']} temporary "
            f"bank glitches ({b['share_percent']}%)."
        )
        actions.append(
            f"Check with Razorpay whether {b['bank']} is having an outage, and consider "
            f"showing customers another method when it is down."
        )
    for item in facts["merchant_fixable"][:2]:
        actions.append(
            f"Fix your settings for '{item['reason']}': {item['payments']} payments "
            f"(₹{inr_text(item['rupees'])}) failed for this, and messaging customers will not help."
        )

    return {
        "headline": (
            f"{facts['payments']} failed payments worth ₹{inr_text(facts['at_stake_rupees'])} "
            f"in the last {facts['days']} days."
        ),
        "points": points,
        "actions": actions,
        "written_by": "template",
    }


class MerchantNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(min_length=5, max_length=200)
    points: List[str] = Field(min_length=1, max_length=5)
    actions: List[str] = Field(min_length=0, max_length=3)


NOTE_SYSTEM = """You write a short weekly note for a small Indian online shop owner about their failed payments.

You get a JSON object of facts. Write:
- headline: one sentence with the most important takeaway.
- points: 2-4 short bullet sentences explaining what happened, in plain words (no jargon like "error_reason").
- actions: 0-3 concrete things the owner can do. Put settings they can fix themselves first.

Rules:
- Use ONLY numbers that appear in the facts, written the same way. Do not add, subtract, round or compute new numbers or percentages.
- If a fact is missing, do not guess it.
- Write rupee amounts as ₹ followed by the number from the facts.
- Plain, calm English. No emojis."""

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUMBER.finditer(text)}


def note_numbers_are_facts(note: MerchantNote, facts: dict) -> bool:
    """Every number in the note must appear somewhere in the facts."""
    allowed = _numbers(json.dumps(facts))
    text = " ".join([note.headline, *note.points, *note.actions])
    return _numbers(text) <= allowed


async def write_note(facts: dict) -> dict:
    """Claude's note, or the template if Claude is off, fails or invents."""
    fallback = template_note(facts)
    if not facts["payments"] or not is_configured():
        return fallback
    try:
        note = await structured(
            system=NOTE_SYSTEM,
            user=json.dumps(facts, ensure_ascii=False),
            schema=MerchantNote,
            max_tokens=2048,
        )
    except ModelUnavailable as exc:
        return {**fallback, "written_by": f"template (AI unavailable: {exc})"[:120]}

    if not note_numbers_are_facts(note, facts):
        return {**fallback, "written_by": "template (AI note used a number not in the facts)"}

    return {**note.model_dump(), "written_by": "ai"}
