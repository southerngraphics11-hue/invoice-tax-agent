"""
invoice_parser.py – Extract structured invoice data from raw email text.

Uses the OpenAI Chat API to parse free-form email content and return a
structured :class:`Invoice` dataclass.  Falls back to simple regex heuristics
when the OpenAI call fails so the agent always produces *some* output.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime

import openai

from gmail_client import RawEmail

logger = logging.getLogger(__name__)

# Maximum characters of email body sent to the LLM (keeps token cost low)
_MAX_BODY_CHARS = 3000

_SYSTEM_PROMPT = """\
You are a financial data extraction assistant. Given the text of an email,
extract invoice or receipt information and return it as valid JSON with
exactly these keys (use null for missing values):

{
  "vendor":       "<vendor or company name>",
  "invoice_number": "<invoice or order number>",
  "date":         "<date in YYYY-MM-DD format>",
  "due_date":     "<due date in YYYY-MM-DD format, or null>",
  "amount":       <total amount as a number, no currency symbol>,
  "currency":     "<3-letter ISO currency code, e.g. USD>",
  "category":     "<expense category, e.g. Software, Hosting, Travel, Office, Other>",
  "description":  "<one-sentence description of what was purchased>"
}

Return ONLY the JSON object, no extra text.
"""


@dataclass
class Invoice:
    """Structured invoice data extracted from a raw email."""

    message_id: str
    vendor: str
    invoice_number: str
    date: str          # YYYY-MM-DD
    due_date: str      # YYYY-MM-DD or empty string
    amount: float
    currency: str
    category: str
    description: str
    sender: str
    subject: str
    year_month: str    # YYYY-MM derived from date, used for sheet grouping


def _parse_amount(raw: str | None) -> float:
    if not raw:
        return 0.0
    cleaned = re.sub(r"[^\d.]", "", str(raw))
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _normalize_date(raw: str | None) -> str:
    """Try to coerce a date string to YYYY-MM-DD.  Returns empty string on failure."""
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    # Accept already-valid YYYY-MM-DD even if strptime failed above
    if re.match(r"\d{4}-\d{2}-\d{2}", raw.strip()):
        return raw.strip()[:10]
    return ""


def _year_month(date_str: str) -> str:
    if date_str and len(date_str) >= 7:
        return date_str[:7]
    return "Unknown"


def _regex_fallback(email: RawEmail) -> dict:
    """Best-effort extraction using regular expressions when the LLM is unavailable."""
    text = f"{email.subject} {email.snippet} {email.body[:2000]}"

    # Amount: look for patterns like $1,234.56 or USD 1234.56
    amount_match = re.search(
        r"(?:total|amount|due|charged)[^\d$]*[\$£€]?\s*([\d,]+\.?\d*)", text, re.I
    ) or re.search(r"[\$£€]\s*([\d,]+\.?\d*)", text)
    amount = _parse_amount(amount_match.group(1)) if amount_match else 0.0

    # Date from email Date header (already set on RawEmail)
    date_str = ""
    date_match = re.search(r"(\d{4}-\d{2}-\d{2})", email.date)
    if date_match:
        date_str = date_match.group(1)
    else:
        # Try to parse RFC 2822 date header
        try:
            from email.utils import parsedate_to_datetime
            date_str = parsedate_to_datetime(email.date).strftime("%Y-%m-%d")
        except Exception:
            pass

    vendor_match = re.search(r"from\s+(.+?)\s*[<\n]", email.sender, re.I)
    vendor = vendor_match.group(1).strip() if vendor_match else email.sender.split("<")[0].strip()

    inv_match = re.search(r"(?:invoice|order|receipt)\s*#?\s*([A-Z0-9\-]+)", text, re.I)
    invoice_number = inv_match.group(1) if inv_match else ""

    return {
        "vendor": vendor or "Unknown",
        "invoice_number": invoice_number,
        "date": date_str,
        "due_date": None,
        "amount": amount,
        "currency": "USD",
        "category": "Other",
        "description": email.subject[:120],
    }


class InvoiceParser:
    """Parses raw emails into structured :class:`Invoice` objects using OpenAI."""

    def __init__(self, api_key: str, model: str = "gpt-4o-mini") -> None:
        self._client = openai.OpenAI(api_key=api_key)
        self._model = model

    def parse(self, email: RawEmail) -> Invoice:
        """Extract invoice data from *email*, returning an :class:`Invoice`.

        Calls the OpenAI API first; falls back to regex heuristics on error.
        """
        data = self._llm_parse(email) or _regex_fallback(email)

        date_str = _normalize_date(data.get("date") or "")
        due_date_str = _normalize_date(data.get("due_date") or "")

        return Invoice(
            message_id=email.message_id,
            vendor=str(data.get("vendor") or "Unknown").strip(),
            invoice_number=str(data.get("invoice_number") or "").strip(),
            date=date_str,
            due_date=due_date_str,
            amount=_parse_amount(data.get("amount")),
            currency=str(data.get("currency") or "USD").strip().upper(),
            category=str(data.get("category") or "Other").strip(),
            description=str(data.get("description") or email.subject[:120]).strip(),
            sender=email.sender,
            subject=email.subject,
            year_month=_year_month(date_str),
        )

    def _llm_parse(self, email: RawEmail) -> dict | None:
        body_excerpt = email.body[:_MAX_BODY_CHARS] if email.body else email.snippet
        user_content = (
            f"Subject: {email.subject}\n"
            f"From: {email.sender}\n"
            f"Date: {email.date}\n\n"
            f"{body_excerpt}"
        )
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                temperature=0,
                max_tokens=512,
            )
            raw_json = response.choices[0].message.content or ""
            return json.loads(raw_json)
        except json.JSONDecodeError as exc:
            logger.warning("LLM returned non-JSON for message %s: %s", email.message_id, exc)
        except openai.OpenAIError as exc:
            logger.warning("OpenAI API error for message %s: %s", email.message_id, exc)
        return None
