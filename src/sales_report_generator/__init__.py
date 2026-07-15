"""Sales report generator — weekly pipeline entry point.

Running this package (or the ``sales-report-generator`` console script) starts a
blocking scheduler that, once a week, loads the sales CSV, summarizes it, renders
it to a PDF, and emails the PDF to the configured recipient. The pipeline and
the weekly trigger live in :mod:`sales_report_generator.scheduler.jobs`; this
module supplies the process entry point: it configures logging, logs the
configured schedule, and starts the blocking loop.

Logging goes to **stderr** rather than a rotating file. A process supervisor —
systemd/journald, Docker logs, ``uv run`` to a terminal — captures and rotates
stderr; the app holds no log-file path in :class:`Settings`, so a rotating file
handler would add a path to configure plus rotation/permissions concerns that a
supervisor already handles. For ad-hoc ``uv run`` the records still reach the
terminal via stderr.
"""

import logging
import sys

from sales_report_generator.config import get_settings
from sales_report_generator.scheduler.jobs import run_scheduler


def _configure_logging() -> None:
    """Configure INFO-level logging to ``stderr`` for the supervisor to capture."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )


def main() -> None:
    """Entry point: configure logging, announce the schedule, start the scheduler.

    A misconfigured ``.env`` surfaces here as a pydantic ``ValidationError`` *before*
    the scheduler starts — failing loudly at startup rather than silently
    misbehaving for a week.

    On Ctrl-C (SIGINT) :func:`run_scheduler` propagates a ``KeyboardInterrupt`` out
    of ``BlockingScheduler.start()`` (this APScheduler version installs no signal
    handlers), caught here so the process exits on a clean shutdown line instead
    of a raw traceback. SIGTERM terminates the process without raising — no
    traceback to suppress — so it needs no handling here.
    """
    settings = get_settings()
    _configure_logging()
    logger = logging.getLogger(__name__)

    # Announce the schedule up front so a manual start can confirm the wiring
    # immediately, without waiting a week for the first fire to reveal a typo.
    logger.info(
        "Starting sales report generator — weekly schedule: %s %02d:00",
        settings.report_schedule_day,
        settings.report_schedule_hour,
    )

    try:
        run_scheduler(settings)
    except KeyboardInterrupt:
        # Start() blocks until the process is interrupted; in this APScheduler
        # version that interrupt arrives as a KeyboardInterrupt rather than a
        # clean shutdown() return. Catch it so a normal Ctrl-C doesn't dump a
        # traceback as the process's last output.
        pass

    logger.info("Sales report generator stopped.")
