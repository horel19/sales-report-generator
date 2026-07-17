"""Generate a formatted PDF weekly sales report from a :class:`WeeklySummary`.

The report is laid out with reportlab's Platypus flowables in this order:

1. Header — report title, the current week's date range, and the generation
   timestamp.
2. Summary totals — current-week revenue and units, each with a week-over-week
   change indicator (up/down arrow and color, or a "no prior data" label when
   there is no prior-week data).
3. Insights — a short natural-language paragraph (from
   :mod:`sales_report_generator.report.insights`, when an API key is configured
   and the call succeeds). The whole section is omitted when no paragraph is
   available; it never shows an empty or placeholder block.
4. Breakdown tables — by product and by region (revenue and units).
5. Top performers — top products and top regions by revenue, highlighted.
6. A bar chart — revenue by product, drawn with reportlab's own charting
   flowables (no matplotlib dependency) and placed beside the product breakdown
   it visualizes. Skipped when there is no product data so an empty week never
   renders a meaningless empty axis frame.

Currency is rendered as ``$1,234.56``; percentage change as ``+150.0%`` with an
arrow. The generator takes a typed summary and writes it to ``output_path``,
returning that path so the mailer can attach the file. An optional
``insights`` paragraph, generated once per run and threaded through by the
orchestrator, is rendered as the Insights section; pass ``None`` (the default)
to omit it.
"""

import html
from datetime import datetime
from pathlib import Path

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from sales_report_generator.processing.transform import (
    ProductBreakdown,
    RegionBreakdown,
    WeeklySummary,
)

# --- Palette (hex strings; converted to reportlab colors where needed) ---
_HEADER_FG = "#2c3e50"
_TABLE_HEADER_BG = "#eef2f7"
_TOP_BG = "#fff8dc"
_GRID = "#cccccc"
_POSITIVE = "#2e7d32"
_NEGATIVE = "#c62828"
_NEUTRAL = "#888888"

# Shared column widths for every breakdown / top-performer table.
_COL_WIDTHS = [3.0 * inch, 1.5 * inch, 1.0 * inch]

# Revenue-by-product bar chart geometry. Capped so category labels stay legible;
# the breakdown table above it already lists every product, so truncating the
# chart to the top earners is a legibility choice, not a data loss.
_CHART_WIDTH = 6.0 * inch
_CHART_HEIGHT = 2.2 * inch
_CHART_MAX_BARS = 8


def format_currency(value: float) -> str:
    """Render a number as currency, e.g. ``$1,234.56``."""
    return f"${value:,.2f}"


def format_pct(change: float | None) -> str:
    """Render a fractional change with a sign and arrow, or a no-data label.

    ``change`` is a fraction (``1.5`` means +150%). A negative change shows a
    down arrow; a positive one an up arrow; ``None`` (no prior week) shows a
    "no prior data" label instead of a bare blank or division error.
    """
    if change is None:
        return "— no prior data"
    pct = change * 100
    if pct > 0:
        return f"▲ +{pct:.1f}%"
    if pct < 0:
        return f"▼ {pct:.1f}%"
    return f"{pct:.1f}%"


def format_week_range(week_start, week_end) -> str:
    """Render a Monday–Sunday range compactly, e.g. ``Jan 15 – Jan 21, 2024``."""
    if week_start.year == week_end.year:
        return f"{week_start:%b} {week_start.day} – {week_end:%b} {week_end.day}, {week_end.year}"
    return (
        f"{week_start:%b} {week_start.day}, {week_start.year}"
        f" – {week_end:%b} {week_end.day}, {week_end.year}"
    )


def _pct_span(change: float | None) -> str:
    """Wrap :func:`format_pct` in a colored ``<font>`` tag for Paragraphs."""
    if change is None:
        return f'<font color="{_NEUTRAL}">{format_pct(change)}</font>'
    pct = change * 100
    hex_color = _POSITIVE if pct > 0 else _NEGATIVE if pct < 0 else _NEUTRAL
    return f'<font color="{hex_color}">{format_pct(change)}</font>'


def _escape_for_paragraph(text: str) -> str:
    """Escape ``&``/``<``/``>`` so model-prose isn't parsed as reportlab markup.

    reportlab ``Paragraph`` renders a small HTML-like subset: a stray ``<`` or
    ``&`` in a model-generated insights paragraph would be read as a tag/entity
    start and could break rendering or drop text. GenAI paragraph text is opaque
    free-form prose, so the three markup-significant characters are escaped
    rather than interpreted. ``html.escape(..., quote=False)`` is used so the
    entity escapes are produced by the stdlib at runtime (and quote characters
    pass through unmodified -- they aren't markup in body text).
    """
    return html.escape(text, quote=False)


def _insights_block(insights: str | None, styles: dict[str, ParagraphStyle]) -> list:
    """The Insights heading + paragraph flowables, or an empty list to omit it.

    The section is emitted only when ``insights`` is a non-blank string — never a
    heading with no paragraph, never a placeholder row. The orchestrator builds
    the paragraph once per run (or passes ``None`` when the feature is off or the
    call failed) and threads the same value here, so the PDF and email always
    show the same paragraph (or both omit it).
    """
    if not insights or not insights.strip():
        return []
    return [
        Paragraph("Insights", styles["heading"]),
        Paragraph(_escape_for_paragraph(insights.strip()), styles["body"]),
    ]


def _styles() -> dict[str, ParagraphStyle]:
    """Build the ParagraphStyles used in the report."""
    base = ParagraphStyle("Base", fontName="Helvetica", fontSize=10, leading=14)
    return {
        "title": ParagraphStyle(
            "Title",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=20,
            spaceAfter=4,
            textColor=colors.HexColor(_HEADER_FG),
        ),
        "subtitle": ParagraphStyle(
            "Subtitle",
            parent=base,
            fontSize=10,
            spaceAfter=2,
            textColor=colors.HexColor(_NEUTRAL),
        ),
        "heading": ParagraphStyle(
            "Heading",
            parent=base,
            fontName="Helvetica-Bold",
            fontSize=13,
            spaceBefore=14,
            spaceAfter=6,
            textColor=colors.HexColor(_HEADER_FG),
        ),
        "body": base,
        "right": ParagraphStyle("Right", parent=base, alignment=TA_RIGHT),
    }


def _breakdown_table(
    rows: list[ProductBreakdown] | list[RegionBreakdown],
    name_header: str,
    name_attr: str,
    styles: dict[str, ParagraphStyle],
    highlight: bool = False,
) -> Table:
    """Build a three-column table (name | revenue | units) with a header row."""
    header = [
        Paragraph(f"<b>{name_header}</b>", styles["body"]),
        Paragraph("<b>Revenue</b>", styles["right"]),
        Paragraph("<b>Units</b>", styles["right"]),
    ]
    data: list[list] = [header]
    if not rows:
        data.append([Paragraph("— no data —", styles["body"]), "", ""])
    else:
        for row in rows:
            data.append(
                [
                    Paragraph(str(getattr(row, name_attr)), styles["body"]),
                    Paragraph(format_currency(row.revenue), styles["right"]),
                    Paragraph(str(row.units), styles["right"]),
                ]
            )

    table = Table(data, colWidths=_COL_WIDTHS)
    table.setStyle(_table_style(highlight))
    return table


def _table_style(highlight: bool = False) -> TableStyle:
    """Shared TableStyle: header tint, grid, alternating row banding."""
    bg = colors.HexColor(_TOP_BG) if highlight else colors.HexColor(_TABLE_HEADER_BG)
    return TableStyle(
        [
            ("BACKGROUND", (0, 0), (-1, 0), bg),
            ("LINEBELOW", (0, 0), (-1, 0), 0.75, colors.HexColor(_HEADER_FG)),
            ("GRID", (0, 1), (-1, -1), 0.25, colors.HexColor(_GRID)),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f7f9fb")]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]
    )


def _summary_table(summary: WeeklySummary, styles: dict[str, ParagraphStyle]) -> Table:
    """Two-column table of current-week totals with week-over-week change."""
    rows = [
        ["Current week revenue", format_currency(summary.current_week.revenue)],
        ["Current week units", str(summary.current_week.units)],
        ["Revenue vs. last week", Paragraph(_pct_span(summary.revenue_pct_change), styles["body"])],
        ["Units vs. last week", Paragraph(_pct_span(summary.units_pct_change), styles["body"])],
    ]
    table = Table(rows, colWidths=[3.0 * inch, 2.5 * inch])
    table.setStyle(
        TableStyle(
            [
                ("FONT", (0, 0), (0, -1), "Helvetica", 10),
                ("FONT", (1, 0), (1, -1), "Helvetica-Bold", 10),
                ("ALIGN", (1, 0), (1, -1), "LEFT"),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor(_GRID)),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return table


def _top_performers(summary: WeeklySummary, styles: dict[str, ParagraphStyle]) -> list:
    """Highlighted top-products and top-regions tables, stacked vertically."""
    products = _breakdown_table(
        summary.top_products_by_revenue, "Product", "product", styles, highlight=True
    )
    regions = _breakdown_table(
        summary.top_regions_by_revenue, "Region", "region", styles, highlight=True
    )
    return [products, Spacer(1, 8), regions]


def _format_axis_currency(value: float) -> str:
    """Whole-dollar currency for bar-chart value-axis ticks, e.g. ``$1,000``.

    Cents are dropped on the axis (a dense scale would overcrowd), but the shape
    still reads as currency so axis ticks never show raw floats like ``1234.5``.
    """
    return f"${value:,.0f}"


def _revenue_by_product_chart(
    rows: list[ProductBreakdown],
) -> Drawing | None:
    """Vertical bar chart of revenue by product, or ``None`` when there's no data.

    Uses at most :data:`_CHART_MAX_BARS` products so the category labels stay
    legible; the breakdown is already revenue-sorted, so the truncated chart
    shows the top earners. Returns ``None`` for an empty breakdown so the report
    skips the chart rather than rendering an empty axis frame.
    """
    if not rows:
        return None

    selected = rows[:_CHART_MAX_BARS]
    labels = [r.product for r in selected]
    values = [r.revenue for r in selected]

    drawing = Drawing(_CHART_WIDTH, _CHART_HEIGHT)
    chart = VerticalBarChart()
    chart.x = 48
    chart.y = 26
    chart.width = _CHART_WIDTH - 58
    chart.height = _CHART_HEIGHT - 36
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontName = "Helvetica"
    chart.categoryAxis.labels.fontSize = 8
    chart.categoryAxis.labels.dy = -2
    chart.valueAxis.valueMin = 0
    chart.valueAxis.labelTextFormat = _format_axis_currency
    chart.valueAxis.labels.fontName = "Helvetica"
    chart.valueAxis.labels.fontSize = 8
    chart.bars[0].fillColor = colors.HexColor(_HEADER_FG)
    chart.bars[0].strokeColor = colors.HexColor(_HEADER_FG)
    drawing.add(chart)
    return drawing


def _build_story(summary: WeeklySummary, insights: str | None = None) -> list:
    """Assemble the ordered list of flowables that make up the report.

    ``insights`` is the pre-built GenAI paragraph threaded through from the
    orchestrator (or ``None``). It's rendered as an Insights section right after
    the Summary; omitted entirely when absent so the report never shows an empty
    placeholder section.
    """
    styles = _styles()
    cw = summary.current_week

    story: list = [
        Paragraph("Weekly Sales Report", styles["title"]),
        Paragraph(format_week_range(cw.week_start, cw.week_end), styles["subtitle"]),
        Paragraph(f"Generated: {datetime.now():%Y-%m-%d %H:%M}", styles["subtitle"]),
        Spacer(1, 10),
        Paragraph("Summary", styles["heading"]),
        _summary_table(summary, styles),
    ]

    # Insights paragraph (optional), placed right after the headline totals.
    story.extend(_insights_block(insights, styles))

    story.extend(
        [
            Paragraph("Breakdown by Product", styles["heading"]),
            _breakdown_table(summary.by_product, "Product", "product", styles),
        ]
    )

    # Revenue-by-product chart, placed beside the breakdown it visualizes.
    # Skipped on an empty week so no axis frame is rendered for nothing.
    chart = _revenue_by_product_chart(summary.by_product)
    if chart is not None:
        story.append(chart)
        story.append(Spacer(1, 12))

    story.extend(
        [
            Paragraph("Breakdown by Region", styles["heading"]),
            _breakdown_table(summary.by_region, "Region", "region", styles),
            Paragraph("Top Performers", styles["heading"]),
            *_top_performers(summary, styles),
        ]
    )
    return story


def generate_pdf_report(
    summary: WeeklySummary, output_path: Path, insights: str | None = None
) -> Path:
    """Render ``summary`` to a PDF at ``output_path`` and return that path.

    The parent directory is created if missing. Returns the path as a
    :class:`pathlib.Path` so the mailer can attach the generated file.

    Args:
        summary: Typed weekly summary to render.
        output_path: Where to write the PDF. A ``str`` is accepted too.
        insights: Optional GenAI paragraph threaded through from the
            orchestrator; rendered as the Insights section, or omitted when
            ``None`` so the report never shows an empty placeholder section.

    Returns:
        The path the PDF was written to.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(str(output_path), pagesize=letter, title="Weekly Sales Report")
    doc.build(_build_story(summary, insights))
    return output_path
