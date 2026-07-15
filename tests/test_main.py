"""Tests for sales_report_generator.main — app entry point wiring.

``get_settings`` and ``run_scheduler`` are monkeypatched so the tests neither
read a local ``.env`` nor start a blocking scheduler. They assert on the
recorded calls and the captured log lines, not on the real pipeline.
"""

import logging
import sys

import sales_report_generator
from sales_report_generator.config import Settings


def _settings(**overrides: object) -> Settings:
    """Minimal valid Settings so main() never reads a local .env."""
    return Settings(
        _env_file=None,
        smtp_username="sender@example.com",
        smtp_password="hunter2",
        report_recipient="owner@example.com",
        smtp_host="smtp.example.com",
        smtp_port=587,
        report_schedule_day="mon",
        report_schedule_hour=8,
        **overrides,
    )


def test_main_configures_logging_and_invokes_scheduler(monkeypatch, caplog):
    settings = _settings()
    monkeypatch.setattr(sales_report_generator, "get_settings", lambda: settings)
    invoked: list[object] = []
    monkeypatch.setattr(sales_report_generator, "run_scheduler", lambda s: invoked.append(s))

    with caplog.at_level(logging.INFO):
        sales_report_generator.main()

    # run_scheduler was called once with the loaded settings (so the scheduler
    # starts with live config, not a stale None default).
    assert invoked == [settings]
    # Startup announces the configured schedule so a manual start can confirm the
    # wiring immediately, without waiting a week for the first fire.
    startup = [r for r in caplog.records if "Starting" in r.getMessage()]
    assert len(startup) == 1
    assert startup[0].levelno == logging.INFO
    assert "mon 08:00" in startup[0].getMessage()
    # And main logs a clean shutdown after run_scheduler returns normally.
    assert any("stopped" in r.getMessage() for r in caplog.records)


def test_main_logs_clean_shutdown_on_keyboard_interrupt(monkeypatch, caplog):
    # In this APScheduler version Ctrl-C propagates from start() as a
    # KeyboardInterrupt (no signal handlers installed); main() must catch it so
    # the process exits on a clean shutdown line rather than a raw traceback.
    monkeypatch.setattr(sales_report_generator, "get_settings", lambda: _settings())

    def raise_on_call(_settings: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(sales_report_generator, "run_scheduler", raise_on_call)

    with caplog.at_level(logging.INFO):
        sales_report_generator.main()  # must not raise

    assert any("stopped" in r.getMessage() for r in caplog.records)


def test_configure_logging_adds_stderr_stream_handler_at_info():
    # Snapshot the root logger so this global side effect doesn't leak: handlers
    # are cleared (otherwise basicConfig is a no-op), the config is applied and
    # asserted, then handlers and level are restored in finally.
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    root.handlers.clear()
    try:
        sales_report_generator._configure_logging()

        assert root.level == logging.INFO
        stream_handlers = [h for h in root.handlers if isinstance(h, logging.StreamHandler)]
        assert len(stream_handlers) == 1
        assert stream_handlers[0].stream is sys.stderr
    finally:
        root.handlers[:] = saved_handlers
        root.level = saved_level
