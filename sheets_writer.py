"""
sheets_writer.py – Write parsed invoices into a Google Sheet.

Sheet layout
------------
* One tab per calendar year (e.g. "2025", "2026").
* Within each tab, rows are grouped by month with a header row and a subtotal.
* A "Summary" tab lists monthly totals and a grand total for easy tax review.

Column layout (per year tab)
-----------------------------
A  Month
B  Date
C  Vendor
D  Invoice #
E  Description
F  Category
G  Amount
H  Currency
I  Due Date
J  Gmail Message ID
"""

import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google.oauth2.credentials import Credentials

from invoice_parser import Invoice

logger = logging.getLogger(__name__)

SHEET_TITLE = "Invoice Tax Tracker"

# Column headers for year tabs
_ROW_HEADERS = [
    "Month", "Date", "Vendor", "Invoice #", "Description",
    "Category", "Amount", "Currency", "Due Date", "Gmail Message ID",
]

# Column headers for the Summary tab
_SUMMARY_HEADERS = ["Year", "Month", "Total Amount (USD)", "Invoice Count"]


@dataclass
class _MonthGroup:
    year_month: str      # "YYYY-MM"
    invoices: list[Invoice]


class SheetsWriter:
    """Writes :class:`Invoice` objects to a Google Sheet."""

    def __init__(self, creds: Credentials) -> None:
        self._service = build("sheets", "v4", credentials=creds)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def write(
        self,
        invoices: list[Invoice],
        spreadsheet_id: str | None = None,
    ) -> str:
        """Write *invoices* to a Google Sheet.

        Creates the spreadsheet if *spreadsheet_id* is not provided.

        Returns:
            The spreadsheet ID.
        """
        if not spreadsheet_id:
            spreadsheet_id = self._create_spreadsheet()
            logger.info("Created new spreadsheet: %s", spreadsheet_id)

        # Group invoices by year, then by month
        by_year: dict[str, list[Invoice]] = defaultdict(list)
        for inv in invoices:
            year = inv.year_month[:4] if len(inv.year_month) >= 4 else "Unknown"
            by_year[year].append(inv)

        existing_sheets = self._get_sheet_titles(spreadsheet_id)

        for year, year_invoices in sorted(by_year.items()):
            self._write_year_tab(spreadsheet_id, year, year_invoices, existing_sheets)

        self._write_summary_tab(spreadsheet_id, by_year, existing_sheets)

        url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"
        logger.info("Spreadsheet updated: %s", url)
        return spreadsheet_id

    # ------------------------------------------------------------------
    # Spreadsheet helpers
    # ------------------------------------------------------------------

    def _create_spreadsheet(self) -> str:
        body = {"properties": {"title": SHEET_TITLE}}
        result = (
            self._service.spreadsheets()
            .create(body=body, fields="spreadsheetId")
            .execute()
        )
        return result["spreadsheetId"]

    def _get_sheet_titles(self, spreadsheet_id: str) -> set[str]:
        meta = (
            self._service.spreadsheets()
            .get(spreadsheetId=spreadsheet_id, fields="sheets.properties.title")
            .execute()
        )
        return {s["properties"]["title"] for s in meta.get("sheets", [])}

    def _ensure_sheet(
        self, spreadsheet_id: str, title: str, existing: set[str]
    ) -> None:
        if title not in existing:
            body = {
                "requests": [
                    {"addSheet": {"properties": {"title": title}}}
                ]
            }
            self._service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id, body=body
            ).execute()
            existing.add(title)

    def _clear_sheet(self, spreadsheet_id: str, sheet_title: str) -> None:
        self._service.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=f"'{sheet_title}'",
            body={},
        ).execute()

    def _append_rows(
        self,
        spreadsheet_id: str,
        sheet_title: str,
        rows: list[list[Any]],
    ) -> None:
        if not rows:
            return
        self._service.spreadsheets().values().append(
            spreadsheetId=spreadsheet_id,
            range=f"'{sheet_title}'!A1",
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": rows},
        ).execute()

    # ------------------------------------------------------------------
    # Year tab
    # ------------------------------------------------------------------

    def _write_year_tab(
        self,
        spreadsheet_id: str,
        year: str,
        invoices: list[Invoice],
        existing_sheets: set[str],
    ) -> None:
        self._ensure_sheet(spreadsheet_id, year, existing_sheets)
        self._clear_sheet(spreadsheet_id, year)

        rows: list[list[Any]] = [_ROW_HEADERS]

        # Group by month within the year
        by_month: dict[str, list[Invoice]] = defaultdict(list)
        for inv in invoices:
            by_month[inv.year_month].append(inv)

        for ym in sorted(by_month):
            month_invoices = by_month[ym]
            month_label = _month_label(ym)

            for inv in sorted(month_invoices, key=lambda i: i.date):
                rows.append([
                    month_label,
                    inv.date,
                    inv.vendor,
                    inv.invoice_number,
                    inv.description,
                    inv.category,
                    inv.amount,
                    inv.currency,
                    inv.due_date,
                    inv.message_id,
                ])

            # Subtotal row for the month
            total = sum(i.amount for i in month_invoices)
            rows.append(["", "", "", "", f"— {month_label} Subtotal —", "", total, "", "", ""])
            rows.append([])  # blank separator

        self._append_rows(spreadsheet_id, year, rows)
        logger.info("Wrote %d invoices to '%s' tab.", len(invoices), year)

    # ------------------------------------------------------------------
    # Summary tab
    # ------------------------------------------------------------------

    def _write_summary_tab(
        self,
        spreadsheet_id: str,
        by_year: dict[str, list[Invoice]],
        existing_sheets: set[str],
    ) -> None:
        title = "Summary"
        self._ensure_sheet(spreadsheet_id, title, existing_sheets)
        self._clear_sheet(spreadsheet_id, title)

        rows: list[list[Any]] = [_SUMMARY_HEADERS]

        grand_total = 0.0
        grand_count = 0

        for year in sorted(by_year):
            by_month: dict[str, list[Invoice]] = defaultdict(list)
            for inv in by_year[year]:
                by_month[inv.year_month].append(inv)

            year_total = 0.0
            for ym in sorted(by_month):
                month_label = _month_label(ym)
                month_invoices = by_month[ym]
                month_total = sum(i.amount for i in month_invoices)
                rows.append([year, month_label, month_total, len(month_invoices)])
                year_total += month_total
                grand_count += len(month_invoices)

            rows.append([year, "— Year Total —", year_total, ""])
            rows.append([])
            grand_total += year_total

        rows.append(["ALL", "Grand Total", grand_total, grand_count])

        self._append_rows(spreadsheet_id, title, rows)
        logger.info("Summary tab written (%d total invoices).", grand_count)


# ------------------------------------------------------------------
# Utilities
# ------------------------------------------------------------------

def _month_label(year_month: str) -> str:
    """Convert 'YYYY-MM' to a human-readable label like 'January 2025'."""
    try:
        from datetime import datetime
        dt = datetime.strptime(year_month, "%Y-%m")
        return dt.strftime("%B %Y")
    except ValueError:
        return year_month
