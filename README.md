# Invoice Tax Agent

An AI agent that scans your Gmail inbox for invoices and receipts, extracts the financial details with OpenAI, and exports everything into a Google Sheet organised by month — ready for tax time.

---

## What it does

1. **Searches Gmail** for emails that look like invoices, receipts, or order confirmations.
2. **Parses each email** using OpenAI (`gpt-4o-mini` by default) to extract: vendor, date, amount, currency, category, invoice number, and a short description.
3. **Writes a Google Sheet** with:
   - One tab per calendar year (rows grouped by month, with monthly subtotals).
   - A **Summary** tab with monthly and yearly totals plus a grand total.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Python 3.10+ | Tested on 3.12 |
| OpenAI API key | <https://platform.openai.com/api-keys> |
| Google Cloud project | Free tier is fine |

---

## Setup

### 1 – Install dependencies

```bash
pip install -r requirements.txt
```

### 2 – Create a Google Cloud project and enable APIs

1. Go to <https://console.cloud.google.com/> and create a new project (or reuse one).
2. Enable the **Gmail API** and the **Google Sheets API** for the project.
3. Go to **APIs & Services → OAuth consent screen** and configure it as an *External* app (add your own Gmail address as a test user while the app is in testing).
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
   - Application type: **Desktop app**
   - Download the resulting JSON file and save it as `credentials.json` in this directory.

### 3 – Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and fill in:

```
OPENAI_API_KEY=sk-...
```

All other variables have sensible defaults (see `.env.example` for details).

### 4 – Run the agent

```bash
python agent.py
```

The **first time** you run it, a browser window opens asking you to authorize access to your Gmail and Google Sheets.  After that, the token is cached in `token.json` and subsequent runs are fully automatic.

When the run completes, the agent prints a link to the Google Sheet:

```
✅  Done!  87 invoices exported.
   Google Sheet: https://docs.google.com/spreadsheets/d/<ID>
```

---

## Options

```
python agent.py --help

  --credentials PATH     Path to OAuth2 client-secrets JSON (default: credentials.json)
  --token PATH           Path to cached token (default: token.json)
  --spreadsheet-id ID    Update an existing sheet instead of creating a new one
  --max-emails N         Max Gmail messages to scan (default: 500)
  --query STRING         Override the Gmail search query
  --openai-model MODEL   OpenAI model (default: gpt-4o-mini)
  --dry-run              Parse emails and print a summary without writing to Sheets
  -v, --verbose          Enable debug logging
```

### Dry run (no Google Sheets write)

```bash
python agent.py --dry-run
```

Prints a month-by-month summary table to the terminal without touching Google Sheets — useful for testing.

### Update an existing sheet

```bash
python agent.py --spreadsheet-id 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgVE2upms
```

The agent will add or refresh the year tabs and Summary tab in place.

---

## Google Sheet layout

### Year tabs (e.g. "2025", "2026")

| Month | Date | Vendor | Invoice # | Description | Category | Amount | Currency | Due Date | Gmail Message ID |
|---|---|---|---|---|---|---|---|---|---|
| January 2025 | 2025-01-03 | Vercel | INV-001 | Pro plan subscription | Hosting | 20.00 | USD | | … |
| … | | | | | | | | | |
| | | | | — January 2025 Subtotal — | | 20.00 | | | |

### Summary tab

| Year | Month | Total Amount (USD) | Invoice Count |
|---|---|---|---|
| 2025 | January 2025 | 20.00 | 1 |
| … | | | |
| 2025 | — Year Total — | 240.00 | |
| ALL | Grand Total | 240.00 | 12 |

---

## Project structure

```
invoice-tax-agent/
├── agent.py            # Main entrypoint
├── auth.py             # Google OAuth2 authentication
├── gmail_client.py     # Gmail API – search & fetch emails
├── invoice_parser.py   # OpenAI invoice data extractor (+ regex fallback)
├── sheets_writer.py    # Google Sheets writer
├── requirements.txt    # Python dependencies
├── .env.example        # Environment variable template
└── README.md
```

---

## Security notes

- `credentials.json` and `token.json` contain sensitive OAuth2 data. Both are listed in `.gitignore` — **never commit them**.
- The agent requests **read-only** Gmail access and **full** Sheets access (needed to create/edit the spreadsheet).
- Your email data is sent to the OpenAI API for parsing.  If that is a concern, set `OPENAI_API_KEY` to an empty string; the agent will fall back to regex-based parsing (less accurate but fully local).
