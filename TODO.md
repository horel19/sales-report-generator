# TODO / Project State

## Status: In Progress

## Completed (tested, committed)
- config.py — Settings via pydantic-settings (tests/test_config.py, 8 tests)
  - incl. report_schedule_day / report_schedule_hour for the weekly cron trigger
- data/loaders.py — CSV loading + row validation (tests/test_loaders.py, 4 tests)
- processing/transform.py — summarize_weekly() -> WeeklySummary (tests/test_transform.py, 7 tests)
- report/pdf_generator.py — generate_pdf_report() (tests/test_pdf_generator.py, 6 tests)
  - Arrow glyphs (▲/▼) in format_pct visually confirmed rendering correctly — no fix needed
- mailer/sender.py — send_report_email() (tests/test_sender.py, 6 tests)
  - STARTTLS on port 587 with post-upgrade EHLO (RFC 3207); multipart/mixed PDF
    attachment; EmailDeliveryError wraps smtplib/socket failures with cause
    preserved; a missing PDF raises raw FileNotFoundError (pre-network, a
    pipeline bug not a delivery failure); body reuses
    format_currency/format_pct/format_week_range from pdf_generator.py
- scheduler/jobs.py — run_weekly_report() + build_scheduler() (tests/test_jobs.py, 7 tests)
  - BlockingScheduler + weekly CronTrigger wired to settings.report_schedule_*
  - run_weekly_report is also the immediate/manual-run entry point
  - Per-run exceptions (SalesDataValidationError, EmailDeliveryError,
    FileNotFoundError, OSError, plus a broad-catch for anything else) are
    logger.exception'd and never re-raised — one bad week logs and stops, the
    scheduler keeps the next scheduled run alive

## In Progress
- Wire main() in __init__.py to call run_scheduler() — the scheduler is built
  and tested but NOTHING invokes it yet, so the app is not runnable end to end.
  This is the last core pipeline piece.

## Deferred (optional add-ons, not in the dependency set yet)
- Google Sheets loader (gspread/google-auth) — credentials/ dir now .gitignored
- google-genai LLM insights feature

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
  re-raises) so one bad week can't kill the long-running process; failures are
  diagnosed from logs, not raised — so a manual run surfaces errors via the log
  rather than a traceback (the logging lastResort handler still prints ERROR+
  to stderr when nothing else is configured)
- Conventional Commits, one concern per commit, no scope prefix
