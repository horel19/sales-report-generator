"""Tests for sales_report_generator.report.pdf_generator — PDF generation."""

from datetime import date
from pathlib import Path

import pandas as pd

from sales_report_generator.processing.transform import summarize_weekly
from sales_report_generator.report.pdf_generator import generate_pdf_report

# Reference Wednesday 2024-01-17 -> current week Mon 2024-01-15..Sun 2024-01-21.
REF = date(2024, 1, 17)

# Current-week-only rows -> prior_week is None (the no-prior-data path).
CURRENT_ONLY = [
    ["2024-01-15", "Widget", "North", 2, 10.00],
    ["2024-01-16", "Gadget", "South", 1, 5.00],
]
# Add prior-week rows -> prior_week populated (the week-over-week change path).
FULL = CURRENT_ONLY + [
    ["2024-01-08", "Widget", "North", 1, 10.00],
    ["2024-01-09", "Gadget", "South", 2, 5.00],
]


def _summary(rows: list[list[object]], reference_date: date = REF):
    """Build a WeeklySummary the way the real pipeline does, from CSV-shaped rows."""
    df = pd.DataFrame(rows, columns=["date", "product", "region", "quantity", "unit_price"])
    return summarize_weekly(df, reference_date=reference_date)


def _is_valid_pdf(path: Path) -> bool:
    """A real PDF starts with the %PDF header and ends with a %%EOF trailer."""
    data = path.read_bytes()
    return data[:4] == b"%PDF" and data.rstrip().endswith(b"%%EOF")


def test_produces_valid_nonempty_pdf(tmp_path: Path):
    out = tmp_path / "report.pdf"
    returned = generate_pdf_report(_summary(FULL), out)

    assert isinstance(returned, Path)
    assert returned == out
    assert out.exists()
    assert out.stat().st_size > 0
    assert _is_valid_pdf(out)


def test_document_title_is_written(tmp_path: Path):
    # reportlab stores the doc title uncompressed in the PDF Info dictionary,
    # so its presence confirms our titled document (not a stub) was written —
    # a content-level check that needs no PDF parsing dependency.
    out = tmp_path / "report.pdf"
    generate_pdf_report(_summary(FULL), out)

    assert b"Weekly Sales Report" in out.read_bytes()


def test_does_not_error_when_prior_week_is_none(tmp_path: Path):
    # No prior-week rows -> prior_week is None. The "no prior data" path must
    # render without crashing: no division on the change, no NoneType access.
    out = tmp_path / "no_prior.pdf"
    generate_pdf_report(_summary(CURRENT_ONLY), out)

    assert out.exists()
    assert out.stat().st_size > 0
    assert _is_valid_pdf(out)


def test_renders_degenerate_empty_week(tmp_path: Path):
    # Empty summary: zero totals, empty product/region breakdowns, no prior
    # week, the bar-chart branch skipped, and "no data" rows in the tables —
    # all must still produce a valid PDF.
    out = tmp_path / "empty.pdf"
    generate_pdf_report(_summary([]), out)

    assert out.exists()
    assert out.stat().st_size > 0
    assert _is_valid_pdf(out)


def test_creates_missing_output_directory(tmp_path: Path):
    # A not-yet-existing parent directory is created by the generator.
    nested = tmp_path / "nested" / "dir" / "report.pdf"
    returned = generate_pdf_report(_summary(FULL), nested)

    assert returned == nested
    assert nested.exists()
    assert _is_valid_pdf(nested)


def test_accepts_string_output_path(tmp_path: Path):
    # The docstring promises str is accepted alongside Path.
    out_str = str(tmp_path / "str.pdf")
    returned = generate_pdf_report(_summary(FULL), out_str)

    assert isinstance(returned, Path)
    assert returned.exists()
    assert _is_valid_pdf(returned)
