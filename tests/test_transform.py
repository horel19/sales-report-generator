"""Tests for sales_report_generator.processing.transform — weekly aggregation."""

from datetime import date

import pandas as pd
import pytest

from sales_report_generator.processing.transform import (
    ProductBreakdown,
    RegionBreakdown,
    WeeklySummary,
    WeekTotals,
    summarize_weekly,
)


def _df(rows: list[list[object]]) -> pd.DataFrame:
    """Build a sales DataFrame shaped like load_sales_data() output (string dates)."""
    return pd.DataFrame(rows, columns=["date", "product", "region", "quantity", "unit_price"])


# Reference Wednesday 2024-01-17 → current week Mon 2024-01-15 .. Sun 2024-01-21,
# prior week Mon 2024-01-08 .. Sun 2024-01-14.
REF = date(2024, 1, 17)


def test_full_summary_counts_current_week_excludes_other_weeks():
    rows = [
        # current week
        ["2024-01-15", "Widget", "North", 2, 10.00],
        ["2024-01-16", "Widget", "South", 1, 10.00],
        ["2024-01-17", "Gadget", "North", 4, 5.00],
        # prior week
        ["2024-01-08", "Widget", "North", 1, 10.00],
        ["2024-01-09", "Gadget", "South", 2, 5.00],
        # outside both weeks — must be excluded
        ["2024-01-22", "Widget", "North", 100, 100.00],
    ]
    summary = summarize_weekly(_df(rows), reference_date=REF)

    assert isinstance(summary, WeeklySummary)
    assert summary.reference_date == REF
    assert summary.current_week == WeekTotals(
        week_start=date(2024, 1, 15), week_end=date(2024, 1, 21), revenue=50.0, units=7
    )
    assert summary.prior_week == WeekTotals(
        week_start=date(2024, 1, 8), week_end=date(2024, 1, 14), revenue=20.0, units=3
    )
    # breakdowns are current-week only, sorted by revenue desc then name asc
    assert summary.by_product == [
        ProductBreakdown(product="Widget", revenue=30.0, units=3),
        ProductBreakdown(product="Gadget", revenue=20.0, units=4),
    ]
    assert summary.by_region == [
        RegionBreakdown(region="North", revenue=40.0, units=6),
        RegionBreakdown(region="South", revenue=10.0, units=1),
    ]
    # top performers are the front slice of the breakdowns
    assert summary.top_products_by_revenue == summary.by_product[:5]
    assert summary.top_regions_by_revenue == summary.by_region[:3]

    # week-over-week pct change as a fraction: +150% revenue, +133.33% units
    assert summary.revenue_pct_change == pytest.approx(1.5)
    assert summary.units_pct_change == pytest.approx(4 / 3, abs=1e-4)


def test_no_prior_week_yields_none_pct_change():
    # All rows fall in the current week; the prior week is empty.
    rows = [
        ["2024-01-15", "Widget", "North", 2, 10.00],
        ["2024-01-17", "Gadget", "South", 1, 5.00],
    ]
    summary = summarize_weekly(_df(rows), reference_date=REF)

    assert summary.current_week.revenue == 25.0
    assert summary.current_week.units == 3
    assert summary.prior_week is None
    assert summary.revenue_pct_change is None
    assert summary.units_pct_change is None


def test_empty_current_week_with_prior_data_reports_negative_change():
    # All data falls in the prior week, so the current week is empty.
    rows = [["2024-01-08", "Widget", "North", 5, 2.00]]
    summary = summarize_weekly(_df(rows), reference_date=REF)

    assert summary.current_week.revenue == 0.0
    assert summary.current_week.units == 0
    assert summary.by_product == []
    assert summary.by_region == []
    assert summary.prior_week is not None
    assert summary.prior_week.revenue == 10.0
    # current 0 vs prior 10 → -100%, a real (negative) change, not None
    assert summary.revenue_pct_change == -1.0


def test_empty_dataframe_is_valid_degenerate_summary():
    summary = summarize_weekly(_df([]), reference_date=REF)

    assert summary.current_week.revenue == 0.0
    assert summary.current_week.units == 0
    assert summary.current_week.week_start == date(2024, 1, 15)
    assert summary.current_week.week_end == date(2024, 1, 21)
    assert summary.prior_week is None
    assert summary.revenue_pct_change is None
    assert summary.units_pct_change is None


def test_top_performers_truncated_to_limits():
    # 6 distinct products (>5) and 4 distinct regions (>3) in the current week.
    rows = [["2024-01-15", f"P{n}", f"R{n % 4}", 1, round(float(n) + 1, 2)] for n in range(6)]
    summary = summarize_weekly(_df(rows), reference_date=REF)

    assert len(summary.by_product) == 6
    assert len(summary.top_products_by_revenue) == 5
    # top performers preserve the revenue-desc ordering of the full breakdown
    assert summary.top_products_by_revenue == summary.by_product[:5]

    assert len(summary.by_region) == 4
    assert len(summary.top_regions_by_revenue) == 3
    assert summary.top_regions_by_revenue == summary.by_region[:3]


def test_default_reference_date_is_today():
    today = date.today()
    rows = [[today.isoformat(), "Widget", "North", 1, 10.00]]
    summary = summarize_weekly(_df(rows))

    assert summary.reference_date == today
    # the current week boundary is computed from today, so today is inside it
    assert summary.current_week.week_start <= today <= summary.current_week.week_end
    assert summary.current_week.revenue == 10.0


def test_input_dataframe_is_not_mutated():
    rows = [["2024-01-15", "Widget", "North", 2, 10.00]]
    df = _df(rows)
    summarize_weekly(df, reference_date=REF)

    assert list(df.columns) == ["date", "product", "region", "quantity", "unit_price"]
    assert "_revenue" not in df.columns
