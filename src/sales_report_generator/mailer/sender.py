"""Email the generated PDF report to the configured recipient via SMTP.

The report is attached to a ``multipart/mixed`` message built with the standard
library's ``email.mime`` classes. The body repeats the week's headline numbers
(revenue, units, and each one's week-over-week change) using the *same*
formatting helpers the PDF uses — ``format_currency`` and ``format_pct`` from
:mod:`sales_report_generator.report.pdf_generator` — so the email and the
attached report can never disagree on how a number is shown. An optional GenAI
``insights`` paragraph, built once per run by the orchestrator and threaded
through to both the PDF and this email, is appended to the body when present and
omitted entirely when absent — so the report and the email always show the same
insights (or both omit it) for a given run.

Delivery runs the STARTTLS sequence for port 587: connect, ``starttls()``,
``login()``, ``send_message()``. A single typed :class:`EmailDeliveryError`
wraps any ``smtplib`` or socket failure and preserves the original cause, so the
scheduler can catch one exception and log a failed run instead of the app
silently believing the email went out.

Security: ``Settings.smtp_password`` is a ``pydantic.SecretStr``. It is unwrapped
with ``.get_secret_value()`` only at the instant it is handed to ``smtplib``, and
this module never logs or includes the password in the error message — so the
secret never reaches logs or a ``repr``.

Port note: this is wired for STARTTLS (port 587 / 25 / 2525). If ``SMTP_PORT``
were ever changed to 465 the connection method would have to change too, from
:class:`smtplib.SMTP` + ``starttls()`` to :class:`smtplib.SMTP_SSL` (implicit
TLS); STARTTLS against an implicit-TLS server fails.
"""

import smtplib
from email import encoders
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from pathlib import Path

from sales_report_generator.config import Settings
from sales_report_generator.processing.transform import WeeklySummary
from sales_report_generator.report.pdf_generator import (
    format_currency,
    format_pct,
    format_week_range,
)


class EmailDeliveryError(Exception):
    """Raised when delivering the report email fails.

    Wraps the underlying ``smtplib``/socket exception (preserved on
    ``__cause__`` via ``raise ... from``) so callers catch a single typed
    exception and can log the host/port context — without the app silently
    succeeding when no email was actually sent.
    """


def send_report_email(
    pdf_path: Path,
    settings: Settings,
    summary: WeeklySummary,
    insights: str | None = None,
) -> None:
    """Send ``pdf_path`` as an email attachment to ``settings.report_recipient``.

    Builds a ``multipart/mixed`` message — a UTF-8 plain-text body summarizing
    the week's headline numbers (and the ``insights`` paragraph when given) plus
    the PDF as an ``application/pdf`` attachment — then connects over SMTP,
    upgrades to TLS, logs in, and sends.

    Args:
        pdf_path: Path to the generated PDF report to attach.
        settings: SMTP and recipient settings. ``smtp_password`` is a
            ``SecretStr`` unwrapped with ``.get_secret_value()`` only at login;
            ``settings`` is never logged or ``repr``'d (that would expose it).
        summary: The weekly summary the PDF was built from; its headline totals
            fill the email body.
        insights: Optional GenAI paragraph built once per run by the orchestrator
            and threaded through to both the PDF and this email. Appended to the
            body when it is a non-blank string; omitted entirely when ``None`` so
            the email and report stay in sync (both show it, or both omit it).

    Raises:
        EmailDeliveryError: If connecting to, authenticating with, or sending
            through the SMTP server fails. The original ``smtplib``/socket error
            is preserved on ``__cause__``.
        FileNotFoundError: If ``pdf_path`` does not exist (raised while reading
            the attachment, before any network step).
    """
    message = _build_message(pdf_path, summary, settings, insights)

    # STARTTLS sequence for port 587: plain connect -> upgrade -> login -> send.
    # NOTE: if SMTP_PORT were ever changed to 465 this would have to use
    # smtplib.SMTP_SSL (implicit TLS) instead of STARTTLS — a different
    # connection method, not just a port change. See the module docstring.
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as smtp:
            smtp.starttls()
            # Re-issue EHLO over the now-encrypted channel per RFC 3207: a server
            # may advertise different (or fewer) AUTH mechanisms after the TLS
            # upgrade, so login() should see the post-TLS capability banner.
            smtp.ehlo()
            smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        # Recipient, host, and port are not secrets, so naming them in the
        # scheduler log is safe and useful; the password is deliberately absent.
        raise EmailDeliveryError(
            f"Failed to send report email to {settings.report_recipient} "
            f"via {settings.smtp_host}:{settings.smtp_port}"
        ) from exc


def _build_message(
    pdf_path: Path,
    summary: WeeklySummary,
    settings: Settings,
    insights: str | None = None,
) -> MIMEMultipart:
    """Assemble the ``multipart/mixed`` email: text body + PDF attachment."""
    current = summary.current_week
    message = MIMEMultipart("mixed")
    message["From"] = settings.smtp_username
    message["To"] = settings.report_recipient
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="sales-report-generator.local")
    # Header() wraps the subject so its non-ASCII dashes (the em-dash here and
    # the en-dash format_week_range emits between the dates) are RFC 2047-encoded
    # under the compat32 mime policy; a bare non-ASCII header value would crash
    # at send time.
    message["Subject"] = Header(
        f"Weekly Sales Report — {format_week_range(current.week_start, current.week_end)}",
        "utf-8",
    )
    message.attach(MIMEText(_email_body(summary, insights), "plain", _charset="utf-8"))
    message.attach(_pdf_attachment(pdf_path))
    return message


def _email_body(summary: WeeklySummary, insights: str | None = None) -> str:
    """Short plain-text summary of the week's headline numbers.

    Uses ``format_currency`` / ``format_pct`` (the PDF helpers) so a reader sees
    the same figures and change arrows in the body and the attachment. The
    ``insights`` paragraph, when a non-blank string, is appended verbatim under a
    short label; when ``None`` the section is omitted entirely so the body never
    shows an empty label or placeholder.
    """
    current = summary.current_week
    lines = [
        f"Weekly Sales Report — {format_week_range(current.week_start, current.week_end)}",
        "",
        f"Revenue this week: {format_currency(current.revenue)}",
        f"  vs. last week: {format_pct(summary.revenue_pct_change)}",
        "",
        f"Units this week: {current.units}",
        f"  vs. last week: {format_pct(summary.units_pct_change)}",
    ]
    # Insights is a plain-text paragraph (no reportlab markup to escape here),
    # so it's appended verbatim; only a non-blank paragraph is shown.
    if insights and insights.strip():
        lines += ["", "Insights:", insights.strip()]
    lines += [
        "",
        "The full breakdown is in the attached PDF.",
        "",
        "— Sales Report Generator",
    ]
    return "\n".join(lines)


def _pdf_attachment(pdf_path: Path) -> MIMEBase:
    """Return ``pdf_path`` as a base64-encoded ``application/pdf`` part."""
    part = MIMEBase("application", "pdf", name=pdf_path.name)
    with open(pdf_path, "rb") as handle:
        part.set_payload(handle.read())
    encoders.encode_base64(part)
    # add_header (not __setitem__) keeps the filename as a real Content-Disposition
    # parameter that Message.get_filename() can recover for tests.
    part.add_header("Content-Disposition", "attachment", filename=pdf_path.name)
    return part
