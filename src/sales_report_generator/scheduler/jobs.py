"""Schedule and run the weekly sales report pipeline with APScheduler.

A :class:`~apscheduler.schedulers.blocking.BlockingScheduler` runs one job — the
full pipeline (``load_sales`` -> ``summarize_weekly`` -> ``generate_insights``
-> ``generate_pdf_report`` -> ``send_report_email``) — on a weekly
:class:`~apscheduler.triggers.cron.CronTrigger` whose day-of-week and hour come
from :class:`Settings`. ``load_sales`` is the source-picking entry point that
reads Google Sheets when both a credentials path and a spreadsheet id are set,
and falls back to the CSV otherwise.

``generate_insights`` is asked *once* per run and the result threaded unchanged
into both outputs: :func:`generate_pdf_report` renders it as the PDF's Insights
section and :func:`send_report_email` appends it to the email body, so the two
never show different insights (or one with it and one without) for the same run.
When the feature is off (no API key) or the call fails it returns ``None`` and
both outputs simply omit the section — the report is delivered regardless.

The job (:func:`run_weekly_report`) is also the entry point for an immediate,
manual run: call it directly to exercise the whole pipeline once without
waiting for the cron schedule — useful to verify the pipeline is healthy before
leaving the scheduler running unattended.

Resilience: a single run never lets an exception escape. The pipeline failures
a week can produce (bad/missing data, a missing sales CSV, a Sheets outage, an
SMTP transport failure) are caught and logged with context; an unanticipated
exception is also caught as a last line of defense so the long-running scheduler
keeps firing future weeks — one bad report must not kill the process.
`generate_insights` itself never raises (it maps any failure to ``None``), so it
can't take a run down even if the GenAI backend is down.
"""

import logging
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from sales_report_generator.config import Settings, get_settings
from sales_report_generator.data.loaders import (
    GoogleSheetsError,
    SalesDataValidationError,
    load_sales,
)
from sales_report_generator.mailer.sender import EmailDeliveryError, send_report_email
from sales_report_generator.processing.transform import summarize_weekly
from sales_report_generator.report.insights import generate_insights
from sales_report_generator.report.pdf_generator import generate_pdf_report

logger = logging.getLogger(__name__)

# Generated PDFs land in the existing output/ directory under a fixed name so
# the most recent report is easy to find; each run overwrites the last.
_REPORT_PDF_PATH = Path("output") / "weekly_sales_report.pdf"

# Pipeline failures a single run can raise, that we log-and-continue on.
# FileNotFoundError is listed explicitly (the common "sales CSV missing" case)
# even though OSError already covers it, so the intent reads off the except line.
# GoogleSheetsError covers a Sheets outage (bad creds, sheet not found, no
# access, network) so a broken week on the Sheets source logs and is skipped.
_HANDLED_ERRORS = (
    SalesDataValidationError,
    GoogleSheetsError,
    EmailDeliveryError,
    FileNotFoundError,
    OSError,
)


def run_weekly_report(settings: Settings | None = None) -> None:
    """Run the full pipeline once: load -> summarize -> PDF -> email.

    This is both the scheduler's job body and the entry point for an immediate
    manual run — call it directly to fire one run without waiting for the cron
    schedule. A failed run is logged with context and never raises, so a
    long-running scheduler keeps future weeks alive (one bad week must not kill
    the process).

    Args:
        settings: Override for testing/manual runs. Defaults to
            :func:`get_settings` so config is re-read from the environment each
            call (a manual run uses live ``.env`` values, not a stale snapshot).
    """
    settings = settings or get_settings()
    try:
        df = load_sales(settings)
        summary = summarize_weekly(df)
        # Ask the GenAI backend for a paragraph ONCE and thread the same value
        # into both outputs, so the PDF and email never show different insights
        # (or one with it and one without) for a single run. Never raises -- it
        # maps any failure to None -- so it can't take a run down either.
        insights = generate_insights(summary, settings)
        pdf_path = generate_pdf_report(summary, _REPORT_PDF_PATH, insights=insights)
        send_report_email(pdf_path, settings, summary, insights=insights)
        logger.info("Weekly sales report delivered to %s", settings.report_recipient)
    except _HANDLED_ERRORS as exc:
        # Bad/missing data, a Sheets outage, a missing sales CSV, or an SMTP
        # transport failure. logger.exception keeps the traceback so the bad week
        # is diagnosable from the log alone, and the scheduler survives into the
        # next run.
        logger.exception("Weekly report run failed (%s)", type(exc).__name__)
    except Exception:  # noqa: BLE001 - a scheduler must outlive one bad week
        # Last line of defense: an unanticipated failure still must not crash
        # the long-running process (which would stop every future report).
        logger.exception("Weekly report run failed (unexpected error)")


def build_scheduler(settings: Settings | None = None) -> BlockingScheduler:
    """Build a blocking scheduler that fires :func:`run_weekly_report` weekly.

    A :class:`CronTrigger` runs the job once a week at the day/hour in
    ``settings``. :class:`BlockingScheduler` is the app's main long-running
    process — start it with :func:`run_scheduler` (which blocks).

    Args:
        settings: Override for testing; defaults to :func:`get_settings`.

    Returns:
        A configured (but not started) blocking scheduler with the weekly job
        registered. Call ``.start()`` on it, or use :func:`run_scheduler`, to
        enter the blocking loop.
    """
    settings = settings or get_settings()
    trigger = CronTrigger(
        day_of_week=settings.report_schedule_day,
        hour=settings.report_schedule_hour,
    )
    scheduler = BlockingScheduler()
    scheduler.add_job(
        run_weekly_report,
        trigger=trigger,
        id="weekly-sales-report",
        name="Generate and email the weekly sales report",
        # Never let two weekly runs overlap: if a run is still going when the
        # next week fires, skip the new one rather than racing on the PDF/email.
        max_instances=1,
    )
    return scheduler


def run_scheduler(settings: Settings | None = None) -> None:
    """Build and start the blocking scheduler (the app's main loop).

    Blocks until the process is interrupted (Ctrl-C / SIGTERM). Intended as the
    app's entry point once ``main()`` is wired to it.
    """
    build_scheduler(settings).start()
