"""Tests for sales_report_generator.mailer.sender — SMTP delivery of the PDF.

No real SMTP server is contacted. ``smtplib.SMTP`` is replaced by a recording
fake so the tests assert on the calls made and the message assembled, never on
network behaviour.
"""

import smtplib
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from pydantic import SecretStr

from sales_report_generator.config import Settings
from sales_report_generator.mailer.sender import EmailDeliveryError, send_report_email
from sales_report_generator.processing.transform import WeeklySummary, summarize_weekly
from sales_report_generator.report.pdf_generator import (
    format_currency,
    format_pct,
    format_week_range,
    generate_pdf_report,
)

# Reference Wednesday 2024-01-17 -> current week Mon 2024-01-15 .. Sun 2024-01-21,
# prior week Mon 2024-01-08 .. Sun 2024-01-14.
REF = date(2024, 1, 17)

# Current: 2*10 + 1*5 = 25.00 / 3 units. Prior: 10 + 10 = 20.00 / 3 units.
# -> revenue change +25.0%, units change 0.0% — distinct values to tie the
# body assertions to known formatted outputs.
FULL = [
    ["2024-01-15", "Widget", "North", 2, 10.00],
    ["2024-01-16", "Gadget", "South", 1, 5.00],
    ["2024-01-08", "Widget", "North", 1, 10.00],
    ["2024-01-09", "Gadget", "South", 2, 5.00],
]


def _summary(rows: list[list[object]] | None = None) -> WeeklySummary:
    """Build a WeeklySummary the way the pipeline does, from CSV-shaped rows."""
    rows = FULL if rows is None else rows
    df = pd.DataFrame(rows, columns=["date", "product", "region", "quantity", "unit_price"])
    return summarize_weekly(df, reference_date=REF)


def _settings(**overrides: object) -> Settings:
    """Minimal valid Settings; tests override what they need.

    ``_env_file=None`` so a stray local ``.env`` on the path can't leak values
    into the test.
    """
    return Settings(
        _env_file=None,
        smtp_username="sender@example.com",
        smtp_password="hunter2",  # coerced into a SecretStr by pydantic
        report_recipient="owner@example.com",
        smtp_host="smtp.example.com",
        smtp_port=587,
        **overrides,
    )


def _write_pdf(tmp_path: Path, summary: WeeklySummary) -> Path:
    """Render ``summary`` to a real PDF so the attachment has bytes to attach."""
    pdf_path = tmp_path / "report.pdf"
    generate_pdf_report(summary, pdf_path)
    return pdf_path


class _FakeSMTP:
    """Recording stand-in for ``smtplib.SMTP``. Acts as its own context manager
    (like the real one) and never suppresses exceptions on exit, so failures
    surface instead of being swallowed by the ``with`` block."""

    # Configured by a test that wants a method to raise; cleared per test.
    raise_on: str | None = None
    failure: Exception | None = None
    instances: list[_FakeSMTP] = []

    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.calls: list[tuple] = []
        _FakeSMTP.instances.append(self)

    def starttls(self) -> None:
        if _FakeSMTP.raise_on == "starttls":
            raise _FakeSMTP.failure
        self.calls.append(("starttls",))

    def ehlo(self) -> None:
        if _FakeSMTP.raise_on == "ehlo":
            raise _FakeSMTP.failure
        self.calls.append(("ehlo",))

    def login(self, username: str, password: str) -> None:
        if _FakeSMTP.raise_on == "login":
            raise _FakeSMTP.failure
        self.calls.append(("login", username, password))

    def send_message(self, message: object) -> None:
        if _FakeSMTP.raise_on == "send_message":
            raise _FakeSMTP.failure
        self.calls.append(("send_message", message))

    def __enter__(self) -> _FakeSMTP:
        return self

    def __exit__(self, *exc_info: object) -> None:
        # Falsy return -> never suppress an in-flight exception (a transport
        # that should not eat errors).
        return None


@pytest.fixture(autouse=True)
def _reset_fake_smtp() -> None:
    """Each test starts on a clean slate and leaves one for the next."""
    _FakeSMTP.raise_on = None
    _FakeSMTP.failure = None
    _FakeSMTP.instances.clear()
    yield
    _FakeSMTP.raise_on = None
    _FakeSMTP.failure = None
    _FakeSMTP.instances.clear()


@pytest.fixture
def smtp_server(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSMTP]:
    """Point the sender's ``smtplib.SMTP`` at the recording fake."""
    monkeypatch.setattr("sales_report_generator.mailer.sender.smtplib.SMTP", _FakeSMTP)
    return _FakeSMTP


def _sent_message(server: _FakeSMTP) -> object:
    """The message object handed to send_message on the one constructed server."""
    return next(call[1] for call in server.instances[0].calls if call[0] == "send_message")


def _text_body(message: object) -> str:
    """Decode the text/plain part of the multipart message."""
    for part in message.get_payload():  # type: ignore[union-attr]
        if part.get_content_type() == "text/plain":
            return part.get_payload(decode=True).decode("utf-8")
    raise AssertionError("message has no text/plain part")


def test_connects_with_starttls_then_ehlo_then_login_then_send(tmp_path: Path, smtp_server):
    summary = _summary()
    pdf = _write_pdf(tmp_path, summary)

    send_report_email(pdf, _settings(), summary)

    server = smtp_server.instances[0]
    assert server.host == "smtp.example.com"
    assert server.port == 587
    # The required order for STARTTLS on port 587: upgrade, re-EHLO on the
    # encrypted channel (RFC 3207), then authenticate, then send.
    assert [call[0] for call in server.calls] == ["starttls", "ehlo", "login", "send_message"]


def test_login_uses_unwrapped_secret_not_the_secretstr_object(tmp_path: Path, smtp_server):
    summary = _summary()

    send_report_email(_write_pdf(tmp_path, summary), _settings(), summary)

    login = next(call for call in smtp_server.instances[0].calls if call[0] == "login")
    assert login[1] == "sender@example.com"
    assert login[2] == "hunter2"  # the unwrapped secret value
    assert not isinstance(login[2], SecretStr)  # not the wrapped object itself


def test_message_has_recipient_subject_and_pdf_attachment(tmp_path: Path, smtp_server):
    summary = _summary()
    pdf = _write_pdf(tmp_path, summary)

    send_report_email(pdf, _settings(), summary)

    message = _sent_message(smtp_server)

    assert message["From"] == "sender@example.com"
    assert message["To"] == "owner@example.com"
    # Subject mentions the current week's date range (the literal ASCII parts of
    # the RFC 2047-encoded subject survive).
    subject = str(message["Subject"])
    assert "Jan 15" in subject
    assert "Jan 21" in subject

    # The whole message must serialize to bytes — an unencoded non-ASCII header
    # would crash here, surfacing before a real send.
    assert isinstance(message.as_bytes(), bytes)

    # The PDF is attached with the right content type, the right filename, and
    # byte-identical payload to the file written to disk.
    pdf_part = next(
        (part for part in message.get_payload() if part.get_content_type() == "application/pdf"),
        None,
    )
    assert pdf_part is not None
    assert pdf_part.get_filename() == "report.pdf"
    assert pdf_part.get_payload(decode=True) == pdf.read_bytes()


def test_body_reuses_pdf_formatting_helpers_for_headline_numbers(tmp_path: Path, smtp_server):
    summary = _summary()

    send_report_email(_write_pdf(tmp_path, summary), _settings(), summary)

    body = _text_body(_sent_message(smtp_server))

    # Same formatted strings the PDF shows — no duplicated/divergent formatting.
    assert f"Revenue this week: {format_currency(summary.current_week.revenue)}" in body
    assert f"Units this week: {summary.current_week.units}" in body
    # both change indicators (revenue change shows an arrow, units change is 0.0%)
    assert format_pct(summary.revenue_pct_change) in body
    assert format_pct(summary.units_pct_change) in body
    assert format_week_range(summary.current_week.week_start, summary.current_week.week_end) in body


def test_smtp_auth_failure_propagates_as_email_delivery_error(tmp_path: Path, smtp_server):
    summary = _summary()
    pdf = _write_pdf(tmp_path, summary)

    smtp_server.raise_on = "login"
    auth_error = smtplib.SMTPAuthenticationError(535, b"5.7.8 bad credentials")
    smtp_server.failure = auth_error

    with pytest.raises(EmailDeliveryError) as exc_info:
        send_report_email(pdf, _settings(), summary)

    # The original cause is preserved for the scheduler's log, not swallowed.
    assert exc_info.value.__cause__ is auth_error


def test_missing_pdf_path_raises_file_not_found_not_email_delivery_error(
    tmp_path: Path, smtp_server
):
    # A missing PDF is a pipeline bug, not a delivery failure: _build_message
    # reads the attachment before the try/except around the network call, so a
    # missing file surfaces as a raw FileNotFoundError rather than the
    # EmailDeliveryError that wraps delivery failures.
    summary = _summary()
    missing_pdf = tmp_path / "does-not-exist.pdf"

    with pytest.raises(FileNotFoundError):
        send_report_email(missing_pdf, _settings(), summary)

    # The failure pre-dates any SMTP connection — no server was constructed.
    assert smtp_server.instances == []


# The insights paragraph is built once per run by the orchestrator and threaded
# through; these pin the email's half: append to the body when present, omit
# entirely when absent (the PDF's half is pinned in test_pdf_generator.py).
INSIGHTS = "South region led the week at $25.00 in revenue, with Gadget up notably."


def test_body_includes_insights_when_provided(tmp_path: Path, smtp_server):
    summary = _summary()
    send_report_email(_write_pdf(tmp_path, summary), _settings(), summary, insights=INSIGHTS)

    body = _text_body(_sent_message(smtp_server))
    # The threaded paragraph appears verbatim under the "Insights:" label.
    assert "Insights:" in body
    assert INSIGHTS in body
    # Labeled paragraph sits between the headline numbers and the sign-off line.
    assert body.index("Insights:") < body.index("The full breakdown is in the attached PDF.")


def test_body_omits_insights_and_label_when_none(tmp_path: Path, smtp_server):
    summary = _summary()
    send_report_email(_write_pdf(tmp_path, summary), _settings(), summary, insights=None)

    body = _text_body(_sent_message(smtp_server))
    # No label, no paragraph, no placeholder -- the whole section is dropped.
    assert "Insights:" not in body
    assert INSIGHTS not in body
    # The headline numbers and sign-off are still all present.
    assert "Revenue this week:" in body
    assert "Units this week:" in body
    assert "The full breakdown is in the attached PDF." in body


@pytest.mark.parametrize("absent", ["", "   ", "\n\t "])
def test_body_omits_insights_for_blank_paragraphs(tmp_path: Path, smtp_server, absent):
    summary = _summary()
    send_report_email(_write_pdf(tmp_path, summary), _settings(), summary, insights=absent)

    body = _text_body(_sent_message(smtp_server))
    # None and any blank-ish value all omit the section exactly as None does.
    assert "Insights:" not in body
    assert "The full breakdown is in the attached PDF." in body
