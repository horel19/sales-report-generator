# TODO / Project State

## Status: In Progress

## Completed (tested, committed)
- config.py — Settings via pydantic-settings (tests/test_config.py, 8 tests)
- data/loaders.py — CSV loading + row validation (tests/test_loaders.py, 4 tests)
- processing/transform.py — summarize_weekly() -> WeeklySummary (tests/test_transform.py, 7 tests)
- report/pdf_generator.py — generate_pdf_report() (tests/test_pdf_generator.py, 6 tests)
  - Arrow glyphs (▲/▼) in format_pct visually confirmed rendering correctly — no fix needed

## In Progress
- mailer/sender.py — CONFIRMED EMPTY, not started. This is the next task.
  - Spec: STARTTLS on port 587, PDF as multipart attachment, SMTP exceptions
    must propagate (no silent failure), reuse format_currency/format_pct from
    pdf_generator.py in the email body, SecretStr must be unwrapped via
    .get_secret_value() before being passed to smtplib
  - tests/test_sender.py: mock smtplib.SMTP, don't hit a real server

## Not Started
- scheduler/jobs.py — APScheduler wiring: load -> process -> generate -> email,
  on a weekly trigger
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