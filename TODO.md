# TODO / Project State

## Status: MVP complete — verified end to end

## Completed (tested, committed)
- config.py — Settings via pydantic-settings (tests/test_config.py, 9 tests)
  - incl. report_schedule_day / report_schedule_hour for the weekly cron trigger
  - incl. google_sheets_spreadsheet_id (blank -> None) and
    google_sheets_worksheet_name (default "Sheet1") for the Sheets source
- data/loaders.py — CSV loading + row validation (tests/test_loaders.py, 4 tests)
  - _validate_sales_dataframe() shared by both sources so row validation is
    identical regardless of where the rows came from
  - Google Sheets alternative source + load_sales() source-picking entry point
    (tests/test_sheets.py, 10 tests): load_sales_data_from_sheet() reads via
    gspread.service_account and wraps gspread/google-auth/transport failures in
    GoogleSheetsError (mirroring EmailDeliveryError, cause preserved); a
    malformed-credentials JSON raises ValueError directly (own catch branch);
    load_sales(settings) uses Sheets only when BOTH a credentials path and a
    spreadsheet id are set, else falls back to CSV; a header-only sheet (headers
    present, zero data rows) reads back as an empty, correctly-columned
    DataFrame instead of failing validation -- the Sheets analogue of a
    header-only CSV
- processing/transform.py — summarize_weekly() -> WeeklySummary (tests/test_transform.py, 7 tests)
- report/pdf_generator.py — generate_pdf_report() (tests/test_pdf_generator.py, 6 tests)
  - Arrow glyphs (▲/▼) in format_pct visually confirmed rendering correctly — no fix needed
- mailer/sender.py — send_report_email() (tests/test_sender.py, 6 tests)
  - STARTTLS on port 587 with post-upgrade EHLO (RFC 3207); multipart/mixed PDF
    attachment; EmailDeliveryError wraps smtplib/socket failures with cause
    preserved; a missing PDF raises raw FileNotFoundError (pre-network, a
    pipeline bug not a delivery failure); body reuses
    format_currency/format_pct/format_week_range from pdf_generator.py
- scheduler/jobs.py — run_weekly_report() + build_scheduler() + run_scheduler() (tests/test_jobs.py, 8 tests)
  - BlockingScheduler + weekly CronTrigger wired to settings.report_schedule_*
  - run_weekly_report routes data loading through load_sales(settings), so the
    source is picked from config without the scheduler branching on settings
  - run_weekly_report is also the immediate/manual-run entry point
  - Per-run exceptions (SalesDataValidationError, GoogleSheetsError,
    EmailDeliveryError, FileNotFoundError, OSError, plus a broad-catch for
    anything else) are logger.exception'd and never re-raised — one bad week
    logs and stops, the scheduler keeps the next scheduled run alive
- __init__.py main() — console entry point (tests/test_main.py, 3 tests)
  - configures INFO logging to stderr, announces the configured schedule, calls
    scheduler.jobs.run_scheduler(), logs a clean shutdown after it returns
  - console script `sales-report-generator` = `sales_report_generator:main`
  - `uv run sales-report-generator` runs the full pipeline end to end

**The full pipeline — load -> transform -> PDF -> email -> schedule — is
runnable end to end via `uv run sales-report-generator`, configured via `.env`.**

**Verified end to end (beyond the test suite):** live manual runs against real
`.env` credentials loaded the data, generated a correct PDF reflecting the
real numbers, and delivered it by email to the configured recipient via
`smtp.gmail.com:587` (STARTTLS) — confirming both correct output and successful
SMTP delivery, not just that the automated tests pass. **Both** source paths are
live-verified: the **CSV** path against the sample data, and the **Google Sheets**
path against a live Google Sheet — a 20-row read through ``load_sales()``
(clean across repeated runs), a header-only sheet validating as an empty,
correctly-columned DataFrame (the empty-sheet fix), and the full pipeline
delivering a real email reading from the sheet — so the once-faked-gspread unit
tests (tests/test_sheets.py) now have a matching live run, and the header-only
(no data this week) path is confirmed on both sources.

## Deferred (optional add-ons, not in the dependency set yet)
- google-genai LLM insights feature — next up

## Known open issues
- pyproject.toml still has the placeholder description "Add your description here"

## Architectural decisions (do not re-litigate these without discussion)
- Week boundary: Monday -> Sunday (see transform.py module docstring)
- Dates: strict ISO YYYY-MM-DD only, validated by pydantic in loaders.py —
  confirm against actual CSV/Sheet export format before loosening this
- Currency/percentage formatting lives in pdf_generator.py
  (format_currency, format_pct) — reuse, don't duplicate, in mailer/sender.py
- Report schedule is env config (report_schedule_day/hour in Settings) over
  hardcoding in jobs.py — day-of-week uses apscheduler cron tokens ("mon")
- Scheduler job swallows pipeline exceptions per run (logger.exception, never
  re-raises) so one bad week can't kill the long-running process
- Logging goes to stderr (no rotating file) — a process supervisor (systemd/
  journald, Docker) captures/rotates it; no log-file path lives in Settings
- APScheduler 3.11.3 installs no signal handlers (verified in the package
  source): start()'s blocking wait propagates KeyboardInterrupt on Ctrl-C, so
  main() catches it for a clean shutdown line; SIGTERM terminates without raising
- data/ ignores real sales data (data/*) but tracks the committed sample
  fixture (data/.gitkeep, data/sample_sales.csv) — live exports dropped there
  stay out of git by default; the app runs out of the box against the sample
- Conventional Commits, one concern per commit, no scope prefix
