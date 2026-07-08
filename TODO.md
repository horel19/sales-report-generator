# TODO / Project State

## Status: In Progress

## Completed (tested, committed)
- config.py — Settings via pydantic-settings (tests/test_config.py, 8 tests)
- data/loaders.py — CSV loading + row validation (tests/test_loaders.py, 4 tests)
- processing/transform.py — summarize_weekly() -> WeeklySummary (tests/test_transform.py, 7 tests)
- report/pdf_generator.py — generate_pdf_report() (tests/test_pdf_generator.py, 6 tests)
  - Arrow glyphs (▲/▼) in format_pct visually confirmed rendering correctly — no fix needed
- mailer/sender.py — send_report_email() (tests/test_sender.py, 5 tests)
  - STARTTLS on port 587, multipart/mixed PDF attachment; EmailDeliveryError
    wraps smtplib/socket failures with cause preserved; body reuses
    format_currency/format_pct/format_week_range from pdf_generator.py

## In Progress
- scheduler/jobs.py — NEXT TASK. APScheduler wiring: load -> process ->
  generate -> email, on a weekly trigger. Catch EmailDeliveryError (and the
  other pipeline errors) per run so one failed week is logged, not fatal.

## Not Started
- Wire main() in __init__.py to actually run the pipeline end to end
- Optional: Google Sheets loader (gspread/google-auth) — deferred, not a
  dependency yet
- Optional: google-genai LLM insights feature — deferred, not a dependency yet

## Known open issues
- pyproject.toml still has the placeholder description "Add your description here"

## Architectural decisions (do not re-litigate these without discussion)
- Week boundary: Monday -> Sunday (see transform.py module docstring)
- Dates: strict ISO YYYY-MM-DD only, validated by pydantic in loaders.py —
  confirm against actual CSV/Sheet export format before loosening this
- Currency/percentage formatting lives in pdf_generator.py
  (format_currency, format_pct) — reuse, don't duplicate, in mailer/sender.py
- Conventional Commits, one concern per commit, no scope prefix