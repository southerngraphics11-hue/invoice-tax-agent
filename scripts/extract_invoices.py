#!/usr/bin/env python3
"""
extract_invoices.py

Scans a Gmail inbox for invoice/receipt emails, uses OpenAI to extract
structured invoice data (vendor, amounts, tax, dates, etc.), and writes
the results to a Google Sheets spreadsheet.

Environment variables required:
    GMAIL_CREDENTIALS_JSON  - Contents of a Google service-account JSON key
                              file that has been granted Gmail read access and
                              Google Sheets read/write access, OR an OAuth2
                              token JSON if you prefer user-based auth.
    OPENAI_API_KEY          - OpenAI API key for invoice data extraction.
    SPREADSHEET_ID          - (Optional) Override the spreadsheet_id in
                              config.yaml.

See README.md for full setup instructions.
"""

import base64
import io
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from pathlib import Path
from typing import Any

import yaml
from dateutil import parser as dateutil_parser
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from openai import OpenAI
from pypdf import PdfReader

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]

SHEET_HEADERS = [
    "message_id",
    "email_date",
    "vendor",
    "invoice_number",
    "invoice_date",
    "due_date",
    "subtotal",
    "tax_amount",
    "tax_rate",
    "total_amount",
    "currency",
    "description",
]

CONFIG_PATH = Path(__file__).parent.parent / "config.yaml"

EXTRACTION_PROMPT = """You are a precise invoice data extraction assistant.
Extract structured invoice data from the text below and return a JSON object
with ONLY these fields:

  vendor          - Company or person who issued the invoice
  invoice_number  - Invoice or order reference number
  invoice_date    - Date the invoice was issued (ISO 8601, e.g. 2024-03-15)
  due_date        - Payment due date (ISO 8601) or empty string
  subtotal        - Amount before tax as a decimal number string, e.g. "120.00"
  tax_amount      - Tax amount as a decimal number string, e.g. "12.00"
  tax_rate        - Tax rate as a percentage string, e.g. "10%" or empty string
  total_amount    - Total amount due as a decimal number string, e.g. "132.00"
  currency        - Three-letter ISO 4217 currency code, e.g. "USD"
  description     - Very brief (≤15 words) description of what was purchased

If a field cannot be determined, use an empty string. Return ONLY valid JSON,
no markdown fences, no commentary.

Invoice text:
---
{text}
---"""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def load_config() -> dict:
    """Load and return the YAML configuration, applying environment overrides."""
    with open(CONFIG_PATH, "r") as fh:
        cfg = yaml.safe_load(fh)

    # Allow environment variable to override spreadsheet_id
    env_sid = os.environ.get("SPREADSHEET_ID")
    if env_sid:
        cfg["sheets"]["spreadsheet_id"] = env_sid

    # Allow workflow input to override days_back
    env_days = os.environ.get("DAYS_BACK")
    if env_days:
        try:
            cfg["gmail"]["days_back"] = int(env_days)
        except ValueError:
            pass

    # Allow workflow inputs to override date range
    env_after = os.environ.get("DATE_AFTER")
    if env_after:
        cfg["gmail"]["date_after"] = env_after

    env_before = os.environ.get("DATE_BEFORE")
    if env_before:
        cfg["gmail"]["date_before"] = env_before

    return cfg


# ---------------------------------------------------------------------------
# Google API helpers
# ---------------------------------------------------------------------------

def build_credentials():
    """Build Google API credentials from the GMAIL_CREDENTIALS_JSON env var."""
    raw = os.environ.get("GMAIL_CREDENTIALS_JSON")
    if not raw:
        raise EnvironmentError(
            "GMAIL_CREDENTIALS_JSON environment variable is not set. "
            "See README.md for setup instructions."
        )
    info = json.loads(raw)
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    # If a subject (user to impersonate) is set, apply domain-wide delegation
    subject = os.environ.get("GMAIL_SUBJECT")
    if subject:
        creds = creds.with_subject(subject)
    return creds


def build_gmail_service(credentials):
    return build("gmail", "v1", credentials=credentials)


def build_sheets_service(credentials):
    return build("sheets", "v4", credentials=credentials)


# ---------------------------------------------------------------------------
# Gmail helpers
# ---------------------------------------------------------------------------

def build_gmail_query(cfg: dict) -> str:
    """Build the Gmail search query with optional date filtering.

    Priority:
      1. ``date_after`` / ``date_before`` in config (absolute date range).
      2. ``days_back`` in config (relative window from now).
      3. No date filter (return all matching emails).
    """
    query = cfg["gmail"]["search_query"]
    date_after = cfg["gmail"].get("date_after", "")
    date_before = cfg["gmail"].get("date_before", "")

    if date_after or date_before:
        # Absolute date range takes priority over days_back
        if date_after:
            query = f"({query}) after:{date_after}"
        if date_before:
            query = f"({query}) before:{date_before}"
        return query

    days_back = cfg["gmail"].get("days_back", 0)
    if days_back and days_back > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days_back)
        date_str = cutoff.strftime("%Y/%m/%d")
        query = f"({query}) after:{date_str}"
    return query


def list_message_ids(gmail, query: str, max_results: int) -> list[str]:
    """Return a list of Gmail message IDs matching *query*."""
    ids: list[str] = []
    page_token = None
    while len(ids) < max_results:
        batch = min(500, max_results - len(ids))
        kwargs: dict[str, Any] = {
            "userId": "me",
            "q": query,
            "maxResults": batch,
        }
        if page_token:
            kwargs["pageToken"] = page_token
        resp = gmail.users().messages().list(**kwargs).execute()
        messages = resp.get("messages", [])
        ids.extend(m["id"] for m in messages)
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return ids[:max_results]


def fetch_message(gmail, message_id: str) -> dict:
    """Fetch a full Gmail message by ID."""
    return (
        gmail.users()
        .messages()
        .get(userId="me", id=message_id, format="raw")
        .execute()
    )


def decode_raw_message(raw_b64: str) -> bytes:
    """Decode a base64url-encoded raw Gmail message."""
    # Add only the necessary padding characters (0, 1, 2, or 3 '=' chars)
    return base64.urlsafe_b64decode(raw_b64 + "=" * (-len(raw_b64) % 4))


def extract_text_from_message(msg_bytes: bytes) -> str:
    """
    Extract plain text from a raw RFC 2822 email message.
    Falls back to stripping HTML tags if no plain-text part is found.
    Also extracts text from PDF attachments.
    """
    email_msg = message_from_bytes(msg_bytes)
    parts: list[str] = []

    for part in email_msg.walk():
        content_type = part.get_content_type()
        disposition = str(part.get("Content-Disposition", ""))

        if content_type == "text/plain" and "attachment" not in disposition:
            payload = part.get_payload(decode=True)
            if payload:
                parts.append(payload.decode("utf-8", errors="replace"))

        elif content_type == "application/pdf" or (
            "attachment" in disposition
            and part.get_filename("").lower().endswith(".pdf")
        ):
            payload = part.get_payload(decode=True)
            if payload:
                try:
                    reader = PdfReader(io.BytesIO(payload))
                    pdf_text = "\n".join(
                        page.extract_text() or "" for page in reader.pages
                    )
                    parts.append(pdf_text)
                except Exception as exc:
                    log.warning("Could not extract PDF text: %s", exc)

    if parts:
        return "\n\n".join(parts)

    # Fall back: strip HTML from the first HTML part
    for part in email_msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True)
            if payload:
                html = payload.decode("utf-8", errors="replace")
                text = re.sub(r"<[^>]+>", " ", html)
                text = re.sub(r"\s+", " ", text).strip()
                return text

    return ""


def get_email_date(msg_bytes: bytes) -> str:
    """Parse and return the email's Date header as an ISO 8601 string."""
    email_msg = message_from_bytes(msg_bytes)
    date_header = email_msg.get("Date", "")
    if not date_header:
        return ""
    try:
        dt = dateutil_parser.parse(date_header)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return date_header


# ---------------------------------------------------------------------------
# OpenAI extraction
# ---------------------------------------------------------------------------

def extract_invoice_data(client: OpenAI, model: str, text: str, max_chars: int = 8000) -> dict:
    """Use OpenAI to extract structured invoice fields from raw text."""
    prompt = EXTRACTION_PROMPT.format(text=text[:max_chars])
    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
    )
    raw_json = response.choices[0].message.content.strip()
    try:
        return json.loads(raw_json)
    except json.JSONDecodeError as exc:
        log.warning("OpenAI returned non-JSON response: %s | error: %s", raw_json, exc)
        return {}


# ---------------------------------------------------------------------------
# Google Sheets helpers
# ---------------------------------------------------------------------------

def ensure_headers(sheets, spreadsheet_id: str, sheet_name: str) -> list[str]:
    """
    Read the first row of the sheet.  If it is empty or does not match
    SHEET_HEADERS, write the headers.  Returns the existing first row so the
    caller can detect the current column layout.
    """
    range_name = f"'{sheet_name}'!1:1"
    result = (
        sheets.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=range_name)
        .execute()
    )
    values = result.get("values")
    existing = values[0] if values else []
    if existing != SHEET_HEADERS:
        sheets.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{sheet_name}'!A1",
            valueInputOption="RAW",
            body={"values": [SHEET_HEADERS]},
        ).execute()
    return existing


def get_existing_message_ids(sheets, spreadsheet_id: str, sheet_name: str) -> set[str]:
    """Return a set of message_id values already present in the sheet."""
    range_name = f"'{sheet_name}'!A:A"
    result = (
        sheets.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range=range_name)
        .execute()
    )
    rows = result.get("values", [])
    # rows[0] is the header row; skip it
    return {row[0] for row in rows[1:] if row}

def append_rows(
    sheets, spreadsheet_id: str, sheet_name: str, rows: list[list[str]]
) -> None:
    """Append *rows* to the sheet."""
    if not rows:
        return
    sheets.spreadsheets().values().append(
        spreadsheetId=spreadsheet_id,
        range=f"'{sheet_name}'!A1",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": rows},
    ).execute()


# ---------------------------------------------------------------------------
# Main workflow
# ---------------------------------------------------------------------------

def process_messages(
    gmail,
    sheets,
    openai_client: OpenAI,
    cfg: dict,
) -> int:
    """
    Fetch invoice emails, extract data, and write to Google Sheets.
    Returns the number of new rows written.
    """
    spreadsheet_id = cfg["sheets"]["spreadsheet_id"]
    sheet_name = cfg["sheets"]["sheet_name"]
    skip_duplicates = cfg["sheets"].get("skip_duplicates", True)
    model = cfg["extraction"]["model"]
    max_chars = cfg["extraction"].get("max_chars", 8000)

    ensure_headers(sheets, spreadsheet_id, sheet_name)

    existing_ids: set[str] = set()
    if skip_duplicates:
        existing_ids = get_existing_message_ids(sheets, spreadsheet_id, sheet_name)
        log.info("Found %d already-processed message IDs in sheet.", len(existing_ids))

    query = build_gmail_query(cfg)
    max_results = cfg["gmail"].get("max_results", 100)
    log.info("Gmail query: %s  (max_results=%d)", query, max_results)

    message_ids = list_message_ids(gmail, query, max_results)
    log.info("Found %d matching emails.", len(message_ids))

    new_rows: list[list[str]] = []

    for message_id in message_ids:
        if skip_duplicates and message_id in existing_ids:
            log.debug("Skipping already-processed message %s", message_id)
            continue

        try:
            raw_msg = fetch_message(gmail, message_id)
            msg_bytes = decode_raw_message(raw_msg["raw"])
            email_date = get_email_date(msg_bytes)
            text = extract_text_from_message(msg_bytes)

            if not text.strip():
                log.warning("No text found in message %s; skipping.", message_id)
                continue

            log.info("Extracting invoice data from message %s …", message_id)
            data = extract_invoice_data(openai_client, model, text, max_chars)

            row = [
                message_id,
                email_date,
                data.get("vendor", ""),
                data.get("invoice_number", ""),
                data.get("invoice_date", ""),
                data.get("due_date", ""),
                data.get("subtotal", ""),
                data.get("tax_amount", ""),
                data.get("tax_rate", ""),
                data.get("total_amount", ""),
                data.get("currency", ""),
                data.get("description", ""),
            ]
            new_rows.append(row)

        except HttpError as exc:
            log.error("Gmail API error for message %s: %s", message_id, exc)
        except Exception as exc:
            log.error("Unexpected error for message %s: %s", message_id, exc)

    if new_rows:
        append_rows(sheets, spreadsheet_id, sheet_name, new_rows)
        log.info("Wrote %d new row(s) to '%s'.", len(new_rows), sheet_name)
    else:
        log.info("No new invoices to write.")

    return len(new_rows)


def main() -> None:
    cfg = load_config()

    openai_api_key = os.environ.get("OPENAI_API_KEY")
    if not openai_api_key:
        log.error("OPENAI_API_KEY environment variable is not set.")
        sys.exit(1)

    if cfg["sheets"]["spreadsheet_id"] == "YOUR_SPREADSHEET_ID":
        log.error(
            "spreadsheet_id is not configured. "
            "Set it in config.yaml or via the SPREADSHEET_ID environment variable."
        )
        sys.exit(1)

    credentials = build_credentials()
    gmail = build_gmail_service(credentials)
    sheets = build_sheets_service(credentials)
    openai_client = OpenAI(api_key=openai_api_key)

    written = process_messages(gmail, sheets, openai_client, cfg)
    log.info("Done. %d new invoice row(s) added.", written)


if __name__ == "__main__":
    main()
