"""
agent.py – Main entrypoint for the Invoice Tax Agent.

Usage
-----
    python agent.py [options]

The agent performs three steps:
  1. Authenticate with Google (Gmail + Sheets) via OAuth2.
  2. Fetch invoice-related emails from Gmail and parse them with OpenAI.
  3. Write the structured invoice data into a Google Sheet.

Run `python agent.py --help` for all options.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s  %(levelname)-8s  %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Invoice Tax Agent – scan Gmail for invoices and export to Google Sheets."
    )
    parser.add_argument(
        "--credentials",
        default=os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json"),
        help="Path to Google OAuth2 client-secrets JSON (default: credentials.json)",
    )
    parser.add_argument(
        "--token",
        default=os.getenv("GOOGLE_TOKEN_FILE", "token.json"),
        help="Path to cached OAuth2 token (default: token.json)",
    )
    parser.add_argument(
        "--spreadsheet-id",
        default=os.getenv("SPREADSHEET_ID", ""),
        help="Existing Google Sheet ID to update (default: create a new sheet)",
    )
    parser.add_argument(
        "--max-emails",
        type=int,
        default=int(os.getenv("MAX_EMAILS", "500")),
        help="Maximum number of Gmail messages to scan (default: 500)",
    )
    parser.add_argument(
        "--query",
        default=None,
        help="Override the Gmail search query",
    )
    parser.add_argument(
        "--openai-model",
        default="gpt-4o-mini",
        help="OpenAI model to use for invoice parsing (default: gpt-4o-mini)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse emails but do not write to Google Sheets",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _setup_logging(args.verbose)
    logger = logging.getLogger("agent")

    # ------------------------------------------------------------------ #
    # Validate configuration
    # ------------------------------------------------------------------ #
    openai_api_key = os.getenv("OPENAI_API_KEY", "")
    if not openai_api_key:
        logger.error(
            "OPENAI_API_KEY is not set.  "
            "Copy .env.example to .env and fill in your OpenAI API key."
        )
        return 1

    # ------------------------------------------------------------------ #
    # Step 1 – Authenticate with Google
    # ------------------------------------------------------------------ #
    logger.info("Authenticating with Google…")
    try:
        from auth import get_credentials
        creds = get_credentials(
            credentials_file=args.credentials,
            token_file=args.token,
        )
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1

    # ------------------------------------------------------------------ #
    # Step 2 – Fetch and parse invoice emails
    # ------------------------------------------------------------------ #
    from gmail_client import GmailClient
    from invoice_parser import InvoiceParser

    logger.info("Scanning Gmail for invoice emails (limit: %d)…", args.max_emails)
    gmail = GmailClient(creds)
    kwargs: dict = {"max_results": args.max_emails}
    if args.query:
        kwargs["query"] = args.query
    raw_emails = gmail.fetch_invoice_emails(**kwargs)

    if not raw_emails:
        logger.warning("No invoice-related emails found.  Nothing to export.")
        return 0

    logger.info("Parsing %d emails with OpenAI (%s)…", len(raw_emails), args.openai_model)
    parser = InvoiceParser(api_key=openai_api_key, model=args.openai_model)

    invoices = []
    for idx, email in enumerate(raw_emails, start=1):
        logger.debug("[%d/%d] Parsing: %s", idx, len(raw_emails), email.subject[:80])
        invoice = parser.parse(email)
        invoices.append(invoice)

    logger.info("Parsed %d invoices.", len(invoices))

    if args.dry_run:
        logger.info("Dry-run mode – skipping Google Sheets export.")
        _print_summary(invoices)
        return 0

    # ------------------------------------------------------------------ #
    # Step 3 – Write to Google Sheets
    # ------------------------------------------------------------------ #
    from sheets_writer import SheetsWriter

    logger.info("Writing to Google Sheets…")
    writer = SheetsWriter(creds)
    sheet_id = writer.write(
        invoices,
        spreadsheet_id=args.spreadsheet_id or None,
    )

    print(
        f"\n✅  Done!  {len(invoices)} invoices exported.\n"
        f"   Google Sheet: https://docs.google.com/spreadsheets/d/{sheet_id}\n"
    )
    return 0


def _print_summary(invoices: list) -> None:
    from collections import defaultdict
    by_ym: dict[str, list] = defaultdict(list)
    for inv in invoices:
        by_ym[inv.year_month].append(inv)

    print(f"\n{'Month':<15} {'Invoices':>8}  {'Total':>12}")
    print("-" * 38)
    grand = 0.0
    for ym in sorted(by_ym):
        month_total = sum(i.amount for i in by_ym[ym])
        grand += month_total
        print(f"{ym:<15} {len(by_ym[ym]):>8}  {month_total:>12,.2f}")
    print("-" * 38)
    print(f"{'TOTAL':<15} {len(invoices):>8}  {grand:>12,.2f}\n")


if __name__ == "__main__":
    sys.exit(main())
