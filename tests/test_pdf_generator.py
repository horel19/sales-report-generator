"""Tests for sales_report_generator.report.pdf_generator — PDF generation."""

import html
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from reportlab.platypus import Paragraph

from sales_report_generator.processing.transform import summarize_weekly
from sales_report_generator.report.pdf_generator import _build_story, generate_pdf_report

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


# The Insights paragraph is built once per run by the orchestrator and threaded
# through; these tests pin the PDF's half of that contract: render when present,
# omit entirely when absent.
INSIGHTS = "South region led the week at $15.00 in revenue, with Gadget up notably."


def _paragraph_texts(summary_rows: list[list[object]], insights: str | None) -> list[str]:
    """Text of every Paragraph flowable in the report's story (order preserved)."""
    summary = _summary(summary_rows)
    return [f.text for f in _build_story(summary, insights) if isinstance(f, Paragraph)]


def test_insights_section_renders_when_paragraph_provided(tmp_path: Path):
    out = tmp_path / "report.pdf"
    generate_pdf_report(_summary(FULL), out, insights=INSIGHTS)

    assert _is_valid_pdf(out)
    texts = _paragraph_texts(FULL, INSIGHTS)
    # The section has both a heading and the threaded paragraph text.
    assert "Insights" in texts
    assert INSIGHTS in texts


def test_insights_section_is_omitted_when_none(tmp_path: Path):
    out = tmp_path / "report.pdf"
    generate_pdf_report(_summary(FULL), out, insights=None)

    assert _is_valid_pdf(out)
    texts = _paragraph_texts(FULL, None)
    # No heading and no stray paragraph -- nothing is rendered for the section.
    assert "Insights" not in texts
    assert not any(INSIGHTS in t for t in texts)


@pytest.mark.parametrize("absent", [None, "", "   ", "\n\t "])
def test_insights_section_is_omitted_for_blank_or_none_paragraphs(tmp_path: Path, absent):
    generated = generate_pdf_report(_summary(FULL), tmp_path / "report.pdf", insights=absent)

    assert _is_valid_pdf(generated)
    texts = _paragraph_texts(FULL, absent)
    # None and any blank-ish value must all omit the section (no empty placeholder).
    assert "Insights" not in texts


def test_insights_paragraph_text_is_escaped_not_parsed_as_markup():
    # reportlab Paragraph renders an HTML-like subset; an unescaped '<' or '&'
    # in opaque model prose would be read as a tag/entity start and could break
    # rendering or drop text. The generator escapes before building the flowable,
    # so reportlab parses the escaped source and the raw markup never reaches it.
    raw = "Sales rose <dramatically> & beat last week."
    # Expected escaped prose is built at runtime with the stdlib (not hand-typed
    # as literal HTML entities) so the assertion can't be silently corrupted.
    escaped = html.escape(raw.strip(), quote=False)
    flowable = next(t for t in _paragraph_texts(FULL, raw) if "Sales rose" in t)
    # The flowable source reportlab parses is exactly the escaped prose.
    assert flowable == escaped
    # The raw '<dramatically>' tag did not survive as markup.
    assert "<dramatically>" not in flowable
