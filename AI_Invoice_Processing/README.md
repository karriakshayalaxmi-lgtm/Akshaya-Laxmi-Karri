# AI Invoice Processing & Finance Operations Assistant

A workshop-friendly Streamlit app for Gemini invoice extraction, image/PDF OCR-style processing, human review, approval tracking, payment status, audit history, finance dashboards, and Excel/CSV exports.

> **Use synthetic invoices only.** Invoice text or images are sent to Gemini. The app saves structured invoice fields and audit history, not original PDFs/images or extracted raw text. This is a teaching demo, not a production accounting/tax system or multi-user finance platform.

## Features

- Side-by-side document preview: Streamlit PDF viewer for PDFs and inline image preview for PNG/JPEG.
- Local PDF pipeline: `pdfplumber` extracts text/tables, `pypdf` validates page count/encryption and provides fallback, then extracted text goes to Gemini. Scanned PDFs/images use Gemini vision/OCR-style processing.
- Editable review of vendor, GSTIN, invoice number, dates, currency, amounts, and line items.
- Validation for missing fields, basic GSTIN format, dates, negative totals, and subtotal/tax arithmetic.
- Duplicate detection by file hash and normalized vendor + invoice number.
- Human approval queue, audit trail, and manual paid/unpaid tracking; no payment is initiated.
- Dashboard for totals by currency, approvals, unpaid balances, overdue invoices, and upcoming due dates.
- Excel workbook and CSV export; invoice Q&A grounded on selected records.
- SQLite-only storage to keep the three-hour workshop simple.

INR approval lanes are demo suggestions only: below ₹10,000 → Manager; ₹10,000–₹50,000 → Finance manager; above ₹50,000 → Admin. GSTIN checking is format-only, not portal verification or tax advice.

## Full visual setup guide

Open `PROJECT_SETUP_GUIDE.html` in a browser. It covers Gemini API key setup, local development, GitHub, Streamlit Community Cloud, secrets, verification, and troubleshooting.

## Run locally (Windows PowerShell)

1. Install Python 3.11 or newer.
2. In PowerShell, create a virtual environment and install packages:

   ```powershell
   cd "C:\path\to\AI_Invoice_Processing"
   py -3 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

3. Create `.env` only if it does not exist; then edit it. This does not overwrite an existing key/password:

   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   notepad .env
   ```

   Set `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-4-hydrogen`, a unique `APP_PASSWORD`, and optionally `SQLITE_PATH=./data/invoices.db`.
4. Start Streamlit:

   ```powershell
   python -m streamlit run app.py
   ```

5. Open the local URL printed by Streamlit (normally `http://localhost:8501`) and sign in with `APP_PASSWORD`.

SQLite is stored at `SQLITE_PATH`. Local default: `./data/invoices.db`; Community Cloud default: `/tmp/invoices.db`. Back up demo records you need before changing or replacing files.

## Deploy on Streamlit Community Cloud

The app reads configuration from local `.env`, process environment variables, or Streamlit Community Cloud Secrets. The Cloud app must be deployed from a GitHub repository.

1. Push the latest project files to your GitHub repository and branch.
2. Sign in to Streamlit Community Cloud with GitHub and authorize access to the repository.
3. Choose **Create app** and select your repository, branch `main`, and main file path `app.py`.
4. In **Advanced settings**, choose Python 3.12 (or another compatible option).
5. In the app's **Secrets** panel, paste TOML like this, replacing all placeholders:

   ```toml
   GEMINI_API_KEY = "paste-your-Gemini-key"
   GEMINI_MODEL = "gemini-4-hydrogen"
   APP_PASSWORD = "choose-a-strong-shared-demo-password"
   APP_TIMEZONE = "Asia/Kolkata"
   APPROVAL_MANAGER_LIMIT_INR = "10000"
   APPROVAL_FINANCE_LIMIT_INR = "50000"
   SQLITE_PATH = "/tmp/invoices.db"
   ```

   Keep the key/password in Streamlit Secrets, not GitHub. The app reads secrets through `st.secrets` on Community Cloud; database storage is SQLite-only.
6. Click **Deploy**, wait for dependencies to install, open the generated app URL, and sign in with `APP_PASSWORD`.

### SQLite on Community Cloud: important

The app writes invoices to `SQLITE_PATH` (default `/tmp/invoices.db` on Community Cloud). Streamlit Community Cloud does not guarantee local file persistence, so that file may be reset after an app restart, rebuild, or platform lifecycle event. This deployment is for a workshop/demo with synthetic, disposable data. It is not suitable for records that must be retained.

## GitHub sync

This Downloads folder is the working copy. Streamlit Community Cloud deploys from GitHub, so push the latest project version before creating/updating the Cloud app. Never commit `.env`, local database files, or real invoices; `.gitignore` excludes them.

## Troubleshooting

- **Incorrect password:** use the exact `APP_PASSWORD` from local `.env` or Community Cloud Secrets; it is case-sensitive. Restart locally or reboot the Cloud app after changing it.
- **Gemini 503:** temporary model-capacity issue; wait and retry later. If needed, set `GEMINI_MODEL` to another model available to your API project.
- **SQLAlchemy says `table invoices already exists`:** update to the latest GitHub commit and reboot the app. Database startup is now locked across concurrent Streamlit sessions and retries the SQLite `already exists` race. The Community Cloud SQLite path defaults to `/tmp/invoices.db`; set `SQLITE_PATH` explicitly in Secrets if needed.
- **Gemini authentication error:** verify the API key in the correct place and remove extra whitespace.
- **Missing module during deploy:** check `requirements.txt`, push the change, then redeploy.
- **Invoices disappear:** SQLite on Community Cloud is temporary; this is expected in the simplified SQLite-only setup.

## Tests

```powershell
python -m unittest discover -s tests -v
python -m compileall -q app.py config.py db.py services.py tests
```

Tests mock Gemini calls and do not need a live API key.
