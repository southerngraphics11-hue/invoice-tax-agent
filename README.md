# invoice-tax-agent

An AI-powered agent that scans your Gmail inbox for invoice and receipt emails,
extracts structured data (vendor, amounts, tax, dates, etc.) using OpenAI, and
writes the results to a Google Sheets spreadsheet automatically on a weekly
schedule via GitHub Actions.

---

## How it works

1. A scheduled GitHub Actions workflow runs every Monday at 08:00 UTC (or on
   demand via **Run workflow**).
2. The workflow calls `scripts/extract_invoices.py`, which:
   - Authenticates to Gmail and Google Sheets using a Google service-account
     key stored as a GitHub secret.
   - Searches your inbox with the query defined in `config.yaml`.
   - For each matching email, extracts plain text (and PDF attachment text).
   - Sends the text to OpenAI and receives structured JSON invoice data.
   - Appends new rows to a Google Sheets spreadsheet, skipping any emails
     already recorded.

---

## Prerequisites

| Requirement | Notes |
|---|---|
| Google Cloud project | Free tier is sufficient |
| Gmail API enabled | Enable in the Google Cloud Console |
| Google Sheets API enabled | Enable in the Google Cloud Console |
| Service account with domain-wide delegation | Required to read a personal Gmail inbox |
| OpenAI API key | [platform.openai.com](https://platform.openai.com) |
| A Google Sheets spreadsheet | Create one and share it with the service account |

---

## Setup

### 1 — Create a Google Cloud service account

1. Open [console.cloud.google.com](https://console.cloud.google.com) and select
   (or create) a project.
2. Go to **APIs & Services → Library** and enable:
   - **Gmail API**
   - **Google Sheets API**
3. Go to **IAM & Admin → Service Accounts → Create Service Account**.
4. Give it a name (e.g. `invoice-agent`) and click **Done**.
5. Open the service account, go to the **Keys** tab, click
   **Add Key → Create new key → JSON**, and download the key file.

### 2 — Grant domain-wide delegation (required for personal Gmail)

1. In the Google Admin console (`admin.google.com`), go to
   **Security → API Controls → Domain-wide Delegation**.
2. Click **Add new** and enter:
   - **Client ID**: the `client_id` from the JSON key file.
   - **OAuth scopes**:
     ```
     https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/spreadsheets
     ```
3. Save.

> **G Suite / Google Workspace accounts only.** If you use a personal
> `@gmail.com` account without a Workspace subscription, domain-wide delegation
> is not available. In that case you will need to use OAuth2 user credentials
> instead, or connect the service account to a Workspace-managed account.

### 3 — Prepare the Google Sheets spreadsheet

1. Create a new Google Sheets spreadsheet (or use an existing one).
2. Copy the spreadsheet ID from the URL:
   `https://docs.google.com/spreadsheets/d/**<SPREADSHEET_ID>**/edit`
3. Share the spreadsheet with the service account email address
   (e.g. `invoice-agent@my-project.iam.gserviceaccount.com`) with **Editor**
   access.

### 4 — Configure the project

Edit `config.yaml` to match your setup:

```yaml
gmail:
  search_query: "subject:invoice OR subject:receipt OR subject:order confirmation"
  max_results: 500
  days_back: 0           # 0 = off when using date_after/date_before
  date_after: "2025/01/01"   # process emails on or after this date
  date_before: "2025/12/31"  # process emails on or before this date

sheets:
  spreadsheet_id: "YOUR_SPREADSHEET_ID"
  sheet_name: "Invoices"
  skip_duplicates: true

extraction:
  model: "gpt-4o"
  max_chars: 8000
```

**Date filtering priority:**
1. `date_after` / `date_before` (absolute range) — used when either is set.
2. `days_back` (relative window from today) — fallback when no absolute range is set.
3. No date filter — when both are cleared and `days_back` is `0`.

### 5 — Add GitHub Actions secrets

In your GitHub repository go to **Settings → Secrets and variables → Actions**
and add the following secrets:

| Secret name | Value |
|---|---|
| `GMAIL_CREDENTIALS_JSON` | The full contents of the service-account JSON key file |
| `GMAIL_SUBJECT` | The Gmail address to impersonate, e.g. `you@yourdomain.com` |
| `OPENAI_API_KEY` | Your OpenAI API key |
| `SPREADSHEET_ID` | The Google Sheets spreadsheet ID (overrides `config.yaml`) |

### 6 — Run the workflow

- **Automatic**: the workflow runs every Monday at 08:00 UTC.
- **Manual (date range)**: go to **Actions → Extract Invoices → Run workflow**
  and fill in the `date_after` and `date_before` inputs to process a specific
  period, e.g. `2025/01/01` – `2025/12/31` for a full-year tax backfill.
- **Manual (rolling window)**: set `days_back` (e.g. `30`) and leave the date
  fields blank to process the last N days.

> **Tip — full-year tax backfill:** The `config.yaml` in this repo is already
> pre-configured with `date_after: 2025/01/01` and `date_before: 2025/12/31`
> and `max_results: 500`.  Just trigger the workflow manually (or run the
> script locally) to pull every invoice email from all of 2025.

---

## Output spreadsheet columns

| Column | Description |
|---|---|
| `message_id` | Gmail message ID (used for duplicate detection) |
| `email_date` | Date the email was received |
| `vendor` | Company or person who issued the invoice |
| `invoice_number` | Invoice or order reference number |
| `invoice_date` | Date the invoice was issued |
| `due_date` | Payment due date |
| `subtotal` | Amount before tax |
| `tax_amount` | Tax amount |
| `tax_rate` | Tax rate percentage |
| `total_amount` | Total amount due |
| `currency` | Three-letter ISO 4217 currency code |
| `description` | Brief description of what was purchased |

---

## Local development

```bash
# Install dependencies
pip install -r requirements.txt

# Set environment variables
export GMAIL_CREDENTIALS_JSON="$(cat path/to/service-account-key.json)"
export GMAIL_SUBJECT="you@yourdomain.com"
export OPENAI_API_KEY="sk-..."
export SPREADSHEET_ID="your-spreadsheet-id"

# Run the script (uses date range from config.yaml by default)
python scripts/extract_invoices.py

# Override the date range at runtime for a specific period
DATE_AFTER="2025/01/01" DATE_BEFORE="2025/12/31" python scripts/extract_invoices.py
```

---

## Project structure

```
.
├── .github/
│   └── workflows/
│       └── extract-invoices.yml   # Scheduled GitHub Actions workflow
├── scripts/
│   └── extract_invoices.py        # Core extraction script
├── config.yaml                    # Configuration template
├── requirements.txt               # Python dependencies
└── README.md                      # This file
```
