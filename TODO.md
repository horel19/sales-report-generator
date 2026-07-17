# TODO / Project State

## Status: MVP complete plus both deferred add-ons — verified end to end

## Completed (tested, committed)
- config.py — Settings via pydantic-settings (tests/test_config.py, 9 tests)
  - incl. report_schedule_day / report_schedule_hour for the weekly cron trigger
  - incl. google_sheets_spreadsheet_id (blank -> None) and
    google_sheets_worksheet_name (default "Sheet1") for the Sheets source
- data/loaders.py — CSV loading + row validation (tests/test_loaders.py, 4 tests)
  - _validate_sales_dataframe() shared by both sources so row validation is
    identical regardless of where the rows came from
  - Google Sheets alternative source + load_sales() source-picking entry point
    (tests/test_sheets.py, 14 tests): load_sales_data_from_sheet() reads via
    gspread.service_account and wraps gspread/google-auth/transport failures in
    GoogleSheetsError (mirroring EmailDeliveryError, cause preserved); a
    malformed-credentials JSON raises ValueError directly (own catch branch);
    load_sales(settings) uses Sheets only when BOTH a credentials path and a
    spreadsheet id are set, else falls back to CSV; a header-only sheet (headers
    present, zero data rows) reads back as an empty, correctly-columned
    DataFrame instead of failing validation -- the Sheets analogue of a
    header-only CSV; transient worksheet-read errors (HTTP 429, or a dropped
    get_all_records call) are retried with backoff before surfacing as
    GoogleSheetsError, so a flaky Sheets API no longer fails a week
- processing/transform.py — summarize_weekly() -> WeeklySummary (tests/test_transform.py, 7 tests)
- report/insights.py — generate_insights(summary, settings) -> str | None
  (tests/test_insights.py, 6 tests, plus render/omit coverage in
  tests/test_pdf_generator.py and tests/test_sender.py): asks the configured
  Gemini model for a short, grounded 2-4 sentence paragraph synthesized ONLY
  from WeeklySummary's figures (current totals, WoW change, top
  products/regions); returns None with no API call when
  settings.google_genai_api_key is unset, and maps any failure
  (auth/quota/timeout/network, or a non-STOP / empty response) to a logged
  WARNING + None — never raises, so the report is always delivered. A 30s
  per-request timeout bounds a wedged GenAI call; the model is
  settings.google_genai_model (default gemini-3.5-flash, routed through
  Settings because model names change often); google-genai is the dependency
  (uv add google-genai). scheduler/jobs.py asks generate_insights exactly ONCE
  per run and threads the SAME paragraph into both generate_pdf_report's
  Insights section and send_report_email's body, so the PDF and email never
  differ (or one has it and one doesn't) for one run — tests/test_jobs.py
  asserts the 5-stage order, the once-call, and the threading (8 tests).
- report/pdf_generator.py — generate_pdf_report() (tests/test_pdf_generator.py, 13 tests)
  - Arrow glyphs (▲/▼) in format_pct visually confirmed rendering correctly — no fix needed
  - Optional "Insights" section rendered after the Summary headline when an
    insights paragraph is threaded in, omitted entirely when None/blank (the
    GenAI prose is escaped so it isn't parsed as reportlab markup)
- mailer/sender.py — send_report_email() (tests/test_sender.py, 11 tests)
  - STARTTLS on port 587 with post-upgrade EHLO (RFC 3207); multipart/mixed PDF
    attachment; EmailDeliveryError wraps smtplib/socket failures with cause
    preserved; a missing PDF raises raw FileNotFoundError (pre-network, a
    pipeline bug not a delivery failure); body reuses
    format_currency/format_pct/format_week_range from pdf_generator.py
  - Optional insights paragraph appended to the body when provided, omitted
    entirely when None/blank — so the email and the attached PDF stay in sync
    (both show the same paragraph, or both omit it)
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

**The full pipeline — load -> summarize -> insights -> PDF -> email -> schedule — is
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

**GenAI insights ON-path live-verified (2026-07-17):** with
GOOGLE_GENAI_API_KEY set, a manual run made one real Gemini API call
(gemini-3.5-flash, ``generativelanguage.googleapis.com`` HTTP 200) and returned
a grounded paragraph naming the week's notable trend in the week's OWN figures
(the West region at $424.91 / 19 units, Gadget at $245.00 / 10 units, and a
−46.0% / −46.4% week-over-week decline) — without inventing any number not in
the summary. ``run_weekly_report`` asked ``generate_insights`` exactly once and
threaded the SAME paragraph into both the PDF's Insights section and the email
body (same object threaded through both call sites), so the read-back of the
written PDF and the captured sent body both contained the identical paragraph,
the real email delivered over STARTTLS to the configured recipient, and the run
read from the live Google Sheet — so the once-mocked tests/test_insights.py
ON-path now has a matching live run, complementing the live CSV + Sheets
verification above. The tolerant OFF-path (no key -> None, no API call) is
unit-tested and was live-checked separately; both paths are now verified.

## Deferred (optional add-ons)
(none) — both optional add-ons that were once deferred are now landed in the
dependency set and complete: the Google Sheets data source (see Completed) and
the GenAI insights paragraph (above). The project is feature-complete beyond
the original MVP scope; the lone remaining open issue is a docs nit (the
placeholder pyproject description — see "Known open issues").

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
