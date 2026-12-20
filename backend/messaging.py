"""Customer messages: the email that carries a recovery link.

Who writes what
---------------
* **Claude writes the wording**: a short, polite note in the customer's
  language (English, Hindi or Telugu) that explains in plain words what went
  wrong and what to do (e.g. "your bank had a brief problem, please try the
  same UPI app again"). This is a job the rules cannot do well.
* **Code adds the facts**: the amount and the payment link are appended by
  code, never written by the model. A draft that contains a URL or an amount
  is rejected and the built-in template is used instead, so a model mistake
  can never send a wrong link or a wrong amount.
* **Templates** are the fallback whenever Claude is not configured or fails.

Safety
------
Every email goes to `TEST_CUSTOMER_EMAIL` and nowhere else, whatever address
the payment record carries. Aviato's data is test data, and a demo must never
email a stranger. At most `AVIATO_EMAIL_MAX_PER_BATCH` (default 3) emails are
really sent per batch; the rest, and every message when Gmail is not
configured, are written to the outbox as dry runs so the dashboard still
shows exactly what would have been sent.
"""

from __future__ import annotations

import asyncio
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from audit import utc_now
from claude_client import ModelUnavailable, is_configured, structured
from database import fetch_one, write
from models import ClassificationResult, PaymentRecord, RecoveryStrategy

LANGUAGES = {"en": "English", "hi": "Hindi", "te": "Telugu"}


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def email_settings() -> dict:
    """Read at call time so `.env` changes and tests take effect."""
    return {
        "user": _env("SMTP_USER"),
        "password": _env("SMTP_APP_PASSWORD").replace(" ", ""),
        "host": _env("SMTP_HOST", "smtp.gmail.com"),
        "port": int(_env("SMTP_PORT", "465") or 465),
        "from_name": _env("EMAIL_FROM_NAME", "Aviato Recovery"),
        "to": _env("TEST_CUSTOMER_EMAIL"),
        "max_per_batch": max(0, int(_env("AVIATO_EMAIL_MAX_PER_BATCH", "3") or 3)),
        "ai_copy": _env("AVIATO_AI_MESSAGES", "true").lower() in {"1", "true", "yes", "on"},
    }


def email_configured() -> bool:
    s = email_settings()
    return bool(s["user"] and s["password"] and s["to"])


# ─────────────────────────── Templates ─────────────────────────────

_CAUSE = {
    "en": {
        "temporary_glitch": "Your bank or payment app had a short technical problem, so the payment did not go through.",
        "customer_mistake": "The payment did not go through because a detail like the OTP, PIN or UPI ID did not match.",
        "needs_other_method": "Your bank could not complete this payment with the method you used.",
        "customer_dropped": "It looks like you left the checkout before paying.",
        "mandate_issue": "Your automatic payment (auto-debit) did not go through this time.",
        "unclear": "Your payment did not go through.",
    },
    "hi": {
        "temporary_glitch": "आपके बैंक या पेमेंट ऐप में थोड़ी देर के लिए तकनीकी दिक्कत थी, इसलिए भुगतान पूरा नहीं हुआ।",
        "customer_mistake": "OTP, PIN या UPI ID जैसी कोई जानकारी मेल नहीं खाई, इसलिए भुगतान पूरा नहीं हुआ।",
        "needs_other_method": "आपका बैंक इस तरीके से यह भुगतान पूरा नहीं कर सका।",
        "customer_dropped": "लगता है आपने भुगतान किए बिना चेकआउट छोड़ दिया।",
        "mandate_issue": "इस बार आपका ऑटो-डेबिट भुगतान नहीं हो पाया।",
        "unclear": "आपका भुगतान पूरा नहीं हुआ।",
    },
    "te": {
        "temporary_glitch": "మీ బ్యాంక్ లేదా పేమెంట్ యాప్‌లో కొద్దిసేపు సాంకేతిక సమస్య వచ్చింది, అందుకే చెల్లింపు పూర్తి కాలేదు.",
        "customer_mistake": "OTP, PIN లేదా UPI ID వంటి వివరాలు సరిపోలకపోవడంతో చెల్లింపు పూర్తి కాలేదు.",
        "needs_other_method": "మీరు ఉపయోగించిన విధానంతో మీ బ్యాంక్ ఈ చెల్లింపును పూర్తి చేయలేకపోయింది.",
        "customer_dropped": "మీరు చెల్లించకుండానే చెక్‌అవుట్ నుండి వెళ్లిపోయినట్లు ఉంది.",
        "mandate_issue": "ఈసారి మీ ఆటో-డెబిట్ చెల్లింపు జరగలేదు.",
        "unclear": "మీ చెల్లింపు పూర్తి కాలేదు.",
    },
}

_ASK = {
    "en": {
        "same": "You can try again with the same method using the link below.",
        "other": "You can pay with a different card, UPI app or bank using the link below.",
        "any": "You can finish your payment using the link below.",
    },
    "hi": {
        "same": "नीचे दिए लिंक से आप उसी तरीके से फिर से भुगतान कर सकते हैं।",
        "other": "नीचे दिए लिंक से आप किसी दूसरे कार्ड, UPI ऐप या बैंक से भुगतान कर सकते हैं।",
        "any": "नीचे दिए लिंक से आप अपना भुगतान पूरा कर सकते हैं।",
    },
    "te": {
        "same": "కింది లింక్ ద్వారా మీరు అదే విధానంతో మళ్లీ చెల్లించవచ్చు.",
        "other": "కింది లింక్ ద్వారా మీరు వేరే కార్డ్, UPI యాప్ లేదా బ్యాంక్‌తో చెల్లించవచ్చు.",
        "any": "కింది లింక్ ద్వారా మీ చెల్లింపును పూర్తి చేయవచ్చు.",
    },
}

_SUBJECT = {
    "en": "Your payment did not go through: finish it in one tap",
    "hi": "आपका भुगतान पूरा नहीं हुआ: एक टैप में पूरा करें",
    "te": "మీ చెల్లింపు పూర్తి కాలేదు: ఒక్క ట్యాప్‌లో పూర్తి చేయండి",
}

_GREETING = {"en": "Hi{name},", "hi": "नमस्ते{name},", "te": "నమస్తే{name},"}
_PAY_LINE = {"en": "Pay {amount}: {url}", "hi": "{amount} का भुगतान करें: {url}", "te": "{amount} చెల్లించండి: {url}"}
_NO_LINK = {
    "en": "(No live link: this message was prepared in simulation mode.)",
    "hi": "(सिमुलेशन मोड: असली लिंक नहीं बना।)",
    "te": "(సిమ్యులేషన్ మోడ్: నిజమైన లింక్ సృష్టించలేదు.)",
}


_LANGUAGE_NAMES = {"english": "en", "hindi": "hi", "telugu": "te"}


def language_for(payment: PaymentRecord) -> str:
    """'hi', 'hi-IN', 'Hindi' all mean Hindi; anything unknown is English."""
    lang = (payment.customer_language or "en").strip().lower()
    lang = _LANGUAGE_NAMES.get(lang, lang.split("-")[0].split("_")[0])
    return lang if lang in LANGUAGES else "en"


def _ask_kind(strategy: RecoveryStrategy) -> str:
    if strategy in (RecoveryStrategy.RETRY_SAME, RecoveryStrategy.RETRY_MANDATE):
        return "same"
    if strategy is RecoveryStrategy.RETRY_ALTERNATE:
        return "other"
    return "any"


def template_copy(
    payment: PaymentRecord, fix_category: str, strategy: RecoveryStrategy
) -> tuple[str, str]:
    lang = language_for(payment)
    cause = _CAUSE[lang].get(fix_category, _CAUSE[lang]["unclear"])
    ask = _ASK[lang][_ask_kind(strategy)]
    return _SUBJECT[lang], f"{cause} {ask}"


# ─────────────────────────── Claude copy ───────────────────────────


class MessageCopy(BaseModel):
    """What Claude may write. No links, no amounts: code adds those."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=3, max_length=120)
    body: str = Field(min_length=10, max_length=700)


COPY_SYSTEM = """You write short payment-recovery messages for an Indian online store's customers.

The customer's payment failed. Write a subject line and a 2-3 sentence body that:
- explains in plain, friendly words what went wrong (use the cause you are given; do not guess another one),
- tells them what to do next (the action you are given),
- is written entirely in the requested language (English, Hindi in Devanagari, or Telugu in Telugu script),
- is calm and respectful: no pressure, no urgency tricks, no emojis, no blame.

Strict rules:
- Do NOT include any link, URL, web address, phone number or email address.
- Do NOT mention the amount, any price or any number of rupees.
- Do NOT include a greeting or a sign-off; they are added for you.
The payment link and the amount are added below your text automatically."""

_COPY_USER = """Language: {language}
Payment method used: {method}
What went wrong: {cause}
What the customer should do: {ask}"""

_FORBIDDEN = re.compile(
    r"(https?://|www\.|rzp\.io|\.com\b|\.in\b|₹|\brs\.?\s*\d|\binr\b|@|\d{3,})",
    re.IGNORECASE,
)


def copy_is_safe(subject: str, body: str) -> bool:
    """Reject a draft that contains a link, an address or an amount."""
    return not (_FORBIDDEN.search(subject) or _FORBIDDEN.search(body))


async def compose(
    payment: PaymentRecord,
    classification: ClassificationResult,
    strategy: RecoveryStrategy,
) -> dict:
    """Subject + body (without greeting, link or amount) and who wrote it."""
    lang = language_for(payment)
    fix = classification.fix_category.value
    subject, body = template_copy(payment, fix, strategy)
    written_by = "template"

    if email_settings()["ai_copy"] and is_configured():
        en_cause = _CAUSE["en"].get(fix, _CAUSE["en"]["unclear"])
        en_ask = _ASK["en"][_ask_kind(strategy)]
        try:
            draft = await structured(
                system=COPY_SYSTEM,
                user=_COPY_USER.format(
                    language=LANGUAGES[lang],
                    method=payment.method,
                    cause=en_cause,
                    ask=en_ask,
                ),
                schema=MessageCopy,
                max_tokens=1024,
            )
            if copy_is_safe(draft.subject, draft.body):
                subject, body, written_by = draft.subject.strip(), draft.body.strip(), "ai"
            else:
                written_by = "template (AI draft rejected: contained a link or amount)"
        except ModelUnavailable:
            written_by = "template (AI unavailable)"

    return {"language": lang, "subject": subject, "body": body, "written_by": written_by}


def render(payment: PaymentRecord, copy: dict, link_url: Optional[str]) -> str:
    """Full plain-text email: greeting + copy + code-inserted amount and link."""
    lang = copy["language"]
    name = f" {payment.customer_name.split()[0]}" if payment.customer_name else ""
    amount = f"₹{payment.amount_inr:,.2f}"
    pay = _PAY_LINE[lang].format(amount=amount, url=link_url) if link_url else _NO_LINK[lang]
    return f"{_GREETING[lang].format(name=name)}\n\n{copy['body']}\n\n{pay}\n"


# ─────────────────────────── Sending ───────────────────────────────


def _send_sync(settings: dict, subject: str, text: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{settings['from_name']} <{settings['user']}>"
    msg["To"] = settings["to"]
    msg.set_content(text)
    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(settings["host"], settings["port"], context=context, timeout=20) as smtp:
        smtp.login(settings["user"], settings["password"])
        smtp.send_message(msg)


async def contacted_recently(key: Optional[str], hours: int = 24) -> bool:
    """Was a message (sent or dry run) addressed to this customer lately?"""
    if not key:
        return False
    row = await fetch_one(
        """SELECT id FROM messages
            WHERE contact_key = ?
              AND status IN ('sent', 'dry_run')
              AND created_at >= datetime('now', ?)
            LIMIT 1""",
        (key, f"-{int(hours)} hours"),
    )
    return row is not None


async def deliver(
    *,
    batch_id: str,
    payment: PaymentRecord,
    copy: dict,
    link_url: Optional[str],
    contact_key: Optional[str],
    allow_send: bool,
) -> dict:
    """Send (or dry-run) one email and record it in the outbox."""
    settings = email_settings()
    text = render(payment, copy, link_url)
    status, error = "dry_run", None
    note = None

    if not email_configured():
        note = "Gmail not configured: dry run"
    elif not allow_send:
        note = f"Per-batch email limit ({settings['max_per_batch']}) reached: dry run"
    else:
        try:
            await asyncio.to_thread(_send_sync, settings, copy["subject"], text)
            status = "sent"
        except (smtplib.SMTPException, OSError) as exc:
            status, error = "failed", f"{type(exc).__name__}: {exc}"[:300]

    to_address = settings["to"] or "(no TEST_CUSTOMER_EMAIL set)"
    async with write() as conn:
        await conn.execute(
            """INSERT INTO messages
                   (batch_id, payment_id, channel, to_address, contact_key,
                    language, subject, body, link_url, status, error,
                    written_by, note, created_at)
               VALUES (?, ?, 'email', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
            (
                batch_id,
                payment.id,
                to_address,
                contact_key,
                copy["language"],
                copy["subject"],
                text,
                link_url,
                status,
                error,
                copy["written_by"],
                note,
            ),
        )

    return {
        "status": status,
        "to": to_address,
        "language": copy["language"],
        "written_by": copy["written_by"],
        "subject": copy["subject"],
        "note": note,
        "error": error,
        "at": utc_now(),
    }
