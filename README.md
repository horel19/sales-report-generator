# Sales Report Generator

Automated weekly sales report generator. Reads sales data from a CSV file (or,
optionally, a Google Sheet), processes it with pandas, generates a formatted PDF
report with reportlab, and emails it on a schedule via APScheduler — so a small
business owner gets a sales summary in their inbox without lifting a finger.

## Stack
- Python (managed with `uv`)
- pandas — data processing
- reportlab — PDF generation
- smtplib — email delivery
- APScheduler — scheduling
- pydantic / pydantic-settings — config & data validation
- google-genai — optional LLM-powered insights
- Google Sheets API — optional data source

## Usage

### Configure

```bash
uv sync
cp .env.example .env
```

Then edit `.env` with real values:

- `SMTP_USERNAME` / `SMTP_PASSWORD` — the sender account. With Gmail
  (`smtp.gmail.com:587`, STARTTLS) the password must be an **App Password**
  (Google Account → 2-Step Verification → App passwords), not your normal
  password.
- `REPORT_RECIPIENT` — address the weekly report is sent to.
- `SALES_DATA_PATH` — path to your sales CSV. Defaults to `data/sample_sales.csv`.
- `GOOGLE_SHEETS_CREDENTIALS_PATH` / `GOOGLE_SHEETS_SPREADSHEET_ID` /
  `GOOGLE_SHEETS_WORKSHEET_NAME` — optional Google Sheet as the data source
  instead of the CSV. Used only when **both** `CREDENTIALS_PATH` and
  `SPREADSHEET_ID` are set; otherwise the CSV above is used. Share the sheet
  with the service account's `client_email` (inside the credentials JSON) as an
  Editor — the API returns permission denied otherwise. `WORKSHEET_NAME`
  defaults to `Sheet1`.
- `REPORT_SCHEDULE_DAY` / `REPORT_SCHEDULE_HOUR` — weekly cron trigger
  (defaults: `mon` and `8`, i.e. Monday 08:00). `day` is an APScheduler
  day-of-week token (`mon`, `tue`, …).

The sample CSV at `data/sample_sales.csv` (20 synthetic rows) is the default
`SALES_DATA_PATH`, so the app runs out of the box. Replace it with a real
export, point `SALES_DATA_PATH` elsewhere, or read from a Google Sheet instead
(configure the Google Sheets vars above). Note `data/` is gitignored except
for the sample, so real sales data dropped there won't be committed.

Each run writes the PDF to `output/weekly_sales_report.pdf` (overwritten).

### One-off run (verify before trusting the scheduler)

Run the full pipeline once — load, summarize, render the PDF, email it — without
starting the scheduler:

```bash
uv run python -c "from sales_report_generator.scheduler.jobs import run_weekly_report; run_weekly_report()"
```

This is the scheduler's job function. Pipeline failures are logged to stderr
rather than raised (so one bad week can't stop future scheduled runs) — a
silent exit with an `ERROR` line means a failure, not success. To get a full
traceback on SMTP failure (e.g. when verifying a Gmail App Password), call the
steps directly so `EmailDeliveryError` propagates:

```bash
uv run python - <<'PY'
from pathlib import Path
from sales_report_generator.config import get_settings
from sales_report_generator.data.loaders import load_sales_data
from sales_report_generator.processing.transform import summarize_weekly
from sales_report_generator.report.pdf_generator import generate_pdf_report
from sales_report_generator.mailer.sender import send_report_email

s = get_settings()
df = load_sales_data(s.sales_data_path)
summary = summarize_weekly(df)
pdf = generate_pdf_report(summary, Path("output/weekly_sales_report.pdf"))
send_report_email(pdf, s, summary)
print(f"sent to {s.report_recipient}; pdf={pdf}")
PY
```

### Start the scheduler

```bash
uv run sales-report-generator
```

Logs `Starting sales report generator — weekly schedule: mon 08:00` to stderr,
then blocks, running the pipeline every week at the configured day/hour.
Ctrl-C stops it cleanly (the last line is a clean shutdown message, not a
traceback). Logs go to stderr for a process supervisor (systemd/journald,
Docker) to capture and rotate.
