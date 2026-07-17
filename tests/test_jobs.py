"""Tests for sales_report_generator.scheduler.jobs — weekly pipeline wiring.

The five pipeline functions are replaced with a recording fake so the tests
never hit real data, call the real GenAI backend, generate a real PDF, or send
real email. They assert on the calls made and the behavior of the scheduler's
error handling, not on the pipeline's internals or APScheduler's timing.
"""

import logging
from pathlib import Path

import pytest
from apscheduler.triggers.cron import CronTrigger

from sales_report_generator.config import Settings
from sales_report_generator.data.loaders import GoogleSheetsError, SalesDataValidationError
from sales_report_generator.mailer.sender import EmailDeliveryError
from sales_report_generator.scheduler.jobs import (
    _REPORT_PDF_PATH,
    build_scheduler,
    run_weekly_report,
)

# The pipeline's call order, as evaluated left to right in run_weekly_report.
_JOB_NAMES = [
    "load_sales",
    "summarize_weekly",
    "generate_insights",
    "generate_pdf_report",
    "send_report_email",
]


def _settings(**overrides: object) -> Settings:
    """Minimal valid Settings; tests override what they need.

    ``_env_file=None`` so a stray local ``.env`` on the path can't leak values
    into the test (e.g. a different SCHEDULE that would shift the cron trigger).
    """
    return Settings(
        _env_file=None,
        smtp_username="sender@example.com",
        smtp_password="hunter2",
        report_recipient="owner@example.com",
        smtp_host="smtp.example.com",
        smtp_port=587,
        sales_data_path=Path("data/sample_sales.csv"),
        **overrides,
    )


class _Pipeline:
    """Recording stand-in for the five pipeline functions imported by jobs.py.

    Each method records its call (name + args) and returns the next stage's
    sentinel, so a test can assert that load's result reached summarize,
    summarize's result reached generate_insights AND send, generate_insights's
    result reached generate AND send, and generate's result reached send.
    ``raise_at`` makes a chosen step raise, to exercise the scheduler's per-run
    resilience.
    """

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        # distinct sentinels so passed-through args are identifiable in assertions
        self.df = object()  # load's result, consumed by summarize
        self.summary = object()  # summarize's result, consumed by generate_insights + send
        self.insights = object()  # generate_insights's result, threaded to generate + send
        self.pdf = object()  # generate's result, consumed by send
        self.raise_at: str | None = None
        self.failure: Exception | None = None

    def _maybe_raise(self, name: str) -> None:
        if name == self.raise_at and self.failure is not None:
            raise self.failure

    def load_sales(self, settings: object) -> object:
        self.calls.append(("load_sales", settings))
        self._maybe_raise("load_sales")
        return self.df

    def summarize_weekly(self, df: object) -> object:
        self.calls.append(("summarize_weekly", df))
        self._maybe_raise("summarize_weekly")
        return self.summary

    def generate_insights(self, summary: object, settings: object) -> object:
        self.calls.append(("generate_insights", summary, settings))
        self._maybe_raise("generate_insights")
        return self.insights

    def generate_pdf_report(
        self, summary: object, out_path: object, insights: object = None
    ) -> object:
        self.calls.append(("generate_pdf_report", summary, out_path, insights))
        self._maybe_raise("generate_pdf_report")
        return self.pdf

    def send_report_email(
        self, pdf: object, settings: object, summary: object, insights: object = None
    ) -> None:
        self.calls.append(("send_report_email", pdf, settings, summary, insights))
        self._maybe_raise("send_report_email")


def _wire(monkeypatch: pytest.MonkeyPatch, pipeline: _Pipeline) -> None:
    """Point every pipeline name jobs.py imported at the recording fake."""
    for name in _JOB_NAMES:
        monkeypatch.setattr(
            f"sales_report_generator.scheduler.jobs.{name}", getattr(pipeline, name)
        )


def test_run_weekly_report_invokes_all_five_in_order_threading_insights_once(monkeypatch):
    pipeline = _Pipeline()
    _wire(monkeypatch, pipeline)
    settings = _settings()

    run_weekly_report(settings=settings)

    assert [c[0] for c in pipeline.calls] == _JOB_NAMES
    # load got the settings — the entry point picks the source from them
    assert pipeline.calls[0] == ("load_sales", settings)
    # summarize got the DataFrame load produced
    assert pipeline.calls[1] == ("summarize_weekly", pipeline.df)
    # generate_insights got (the summary summarize produced, the settings)
    assert pipeline.calls[2] == ("generate_insights", pipeline.summary, settings)
    # generate got (the summary, the module's output PDF path, the SAME insights)
    assert pipeline.calls[3] == (
        "generate_pdf_report",
        pipeline.summary,
        _REPORT_PDF_PATH,
        pipeline.insights,
    )
    # send got (the PDF generate produced, settings, the summary, the SAME insights)
    assert pipeline.calls[4] == (
        "send_report_email",
        pipeline.pdf,
        settings,
        pipeline.summary,
        pipeline.insights,
    )
    # The GenAI backend is asked exactly ONCE per run and the same paragraph is
    # threaded to both outputs — never two calls (one per output), which would
    # risk the PDF and email showing different paragraphs for a single week.
    assert [c[0] for c in pipeline.calls].count("generate_insights") == 1


@pytest.mark.parametrize(
    "step, exc",
    [
        ("load_sales", SalesDataValidationError("bad data")),
        ("load_sales", GoogleSheetsError("sheets down")),  # Sheets outage is handled too
        ("summarize_weekly", ValueError("bad transform")),  # exercises the broad catch
        ("generate_pdf_report", OSError("disk full")),
        ("send_report_email", EmailDeliveryError("smtp down")),
    ],
    ids=["bad-data", "sheets-outage", "bad-transform", "disk-full", "smtp-down"],
)
def test_failure_in_a_step_is_logged_not_raised(monkeypatch, caplog, step, exc):
    pipeline = _Pipeline()
    pipeline.raise_at = step
    pipeline.failure = exc
    _wire(monkeypatch, pipeline)

    with caplog.at_level(logging.ERROR):
        # Must not raise — the scheduler must survive a bad week.
        result = run_weekly_report(settings=_settings())

    assert result is None
    # Logged at ERROR with the pipeline's traceback attached (logger.exception).
    failed_runs = [r for r in caplog.records if "Weekly report run failed" in r.getMessage()]
    assert len(failed_runs) == 1
    assert failed_runs[0].exc_info is not None
    # Steps after the failing one were never reached.
    called = [c[0] for c in pipeline.calls]
    for later_step in _JOB_NAMES[_JOB_NAMES.index(step) + 1 :]:
        assert later_step not in called
    # The failing step itself was called (and is the one logged with its traceback).
    assert step in called


def test_immediate_run_fires_pipeline_without_any_scheduler(monkeypatch):
    # The immediate trigger is run_weekly_report() alone. Guard the scheduling
    # machinery so the test fails loudly if a scheduler is ever pulled in,
    # rather than merely re-asserting that the pipeline ran (the happy path
    # already covers that) — this pins the "independent of the cron schedule"
    # contract.
    def _boom(*_args: object, **_kwargs: object) -> None:
        pytest.fail("immediate run must not build a scheduler")

    monkeypatch.setattr("sales_report_generator.scheduler.jobs.BlockingScheduler", _boom)
    monkeypatch.setattr("sales_report_generator.scheduler.jobs.build_scheduler", _boom)

    pipeline = _Pipeline()
    _wire(monkeypatch, pipeline)

    run_weekly_report(settings=_settings())

    assert [c[0] for c in pipeline.calls] == _JOB_NAMES


def test_build_scheduler_registers_weekly_job_honoring_settings():
    settings = _settings(report_schedule_day="mon", report_schedule_hour=8)

    scheduler = build_scheduler(settings=settings)

    job = scheduler.get_job("weekly-sales-report")
    assert job is not None
    assert job.func is run_weekly_report
    assert isinstance(job.trigger, CronTrigger)
    # The trigger was actually built from the configured day/hour (str() of the
    # built trigger matches str() of one constructed from the same settings —
    # excludes e.g. a stray '*' where the configured value should be).
    expected = CronTrigger(
        day_of_week=settings.report_schedule_day, hour=settings.report_schedule_hour
    )
    assert str(job.trigger) == str(expected)
