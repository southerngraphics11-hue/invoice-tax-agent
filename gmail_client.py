"""
gmail_client.py – Fetch invoice-related emails from Gmail.

The client searches for emails whose subject or body contain common
invoice/receipt keywords, then returns the plain-text (or html-stripped)
body of each matching message so the parser can extract the financial data.
"""

import base64
import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google.oauth2.credentials import Credentials

logger = logging.getLogger(__name__)

# Gmail search query – covers most invoice and receipt scenarios
INVOICE_QUERY = (
    "subject:(invoice OR receipt OR billing OR payment OR \"order confirmation\") "
    "OR (invoice OR receipt) "
    "has:attachment OR (invoice total amount due) "
    "-in:spam -in:trash"
)


class _HTMLStripper(HTMLParser):
    """Minimal HTML-to-text converter."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self._parts.append(data)

    def get_text(self) -> str:
        return " ".join(self._parts)


def _strip_html(html: str) -> str:
    stripper = _HTMLStripper()
    stripper.feed(html)
    return stripper.get_text()


def _decode_body(data: str) -> str:
    """Base64url-decode a Gmail message part body."""
    padded = data + "=" * (4 - len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _extract_text(payload: dict) -> str:
    """Recursively extract plain text from a message payload."""
    mime_type: str = payload.get("mimeType", "")
    body_data: str = (payload.get("body") or {}).get("data", "")

    if mime_type == "text/plain" and body_data:
        return _decode_body(body_data)

    if mime_type == "text/html" and body_data:
        return _strip_html(_decode_body(body_data))

    for part in payload.get("parts") or []:
        text = _extract_text(part)
        if text:
            return text

    return ""


@dataclass
class RawEmail:
    """Minimal representation of a fetched email."""

    message_id: str
    subject: str
    sender: str
    date: str
    snippet: str
    body: str
    attachment_names: list[str] = field(default_factory=list)


def _header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _collect_attachment_names(payload: dict) -> list[str]:
    names: list[str] = []
    for part in payload.get("parts") or []:
        filename = part.get("filename", "")
        if filename:
            names.append(filename)
        names.extend(_collect_attachment_names(part))
    return names


class GmailClient:
    """Thin wrapper around the Gmail API for fetching invoice emails."""

    def __init__(self, creds: Credentials) -> None:
        self._service = build("gmail", "v1", credentials=creds)

    def fetch_invoice_emails(
        self,
        max_results: int = 500,
        query: str = INVOICE_QUERY,
    ) -> list[RawEmail]:
        """Search Gmail and return a list of :class:`RawEmail` objects.

        Args:
            max_results: Maximum number of messages to return.
            query: Gmail search query string.

        Returns:
            A list of raw email objects, oldest-first.
        """
        emails: list[RawEmail] = []
        page_token: str | None = None

        while len(emails) < max_results:
            batch_size = min(100, max_results - len(emails))
            try:
                result = (
                    self._service.users()
                    .messages()
                    .list(
                        userId="me",
                        q=query,
                        maxResults=batch_size,
                        pageToken=page_token,
                    )
                    .execute()
                )
            except HttpError as exc:
                logger.error("Gmail API error while listing messages: %s", exc)
                break

            messages = result.get("messages") or []
            if not messages:
                break

            for msg_stub in messages:
                email = self._fetch_message(msg_stub["id"])
                if email:
                    emails.append(email)

            page_token = result.get("nextPageToken")
            if not page_token:
                break

        logger.info("Fetched %d invoice-related emails from Gmail.", len(emails))
        return emails

    def _fetch_message(self, message_id: str) -> RawEmail | None:
        try:
            msg = (
                self._service.users()
                .messages()
                .get(userId="me", id=message_id, format="full")
                .execute()
            )
        except HttpError as exc:
            logger.warning("Could not fetch message %s: %s", message_id, exc)
            return None

        payload = msg.get("payload") or {}
        headers = payload.get("headers") or []

        subject = _header(headers, "Subject")
        sender = _header(headers, "From")
        date = _header(headers, "Date")
        snippet = msg.get("snippet", "")
        body = _extract_text(payload)
        attachments = _collect_attachment_names(payload)

        return RawEmail(
            message_id=message_id,
            subject=subject,
            sender=sender,
            date=date,
            snippet=snippet,
            body=body,
            attachment_names=attachments,
        )
