"""Transform loaded sales data into a typed weekly summary for reporting.

The summary covers a single **Monday → Sunday** week (the week containing a
reference date, today by default) and the immediately preceding Monday → Sunday
week for week-over-week comparison. Output is a pydantic model so the report
generator consumes a type-checked structure rather than an ad-hoc dict.

Week boundary: weeks run Monday → Sunday, matching Python's ``date.weekday()``
where Monday is 0. The reference date picks the *current* week; the *prior* week
is the seven days immediately before that Monday.
"""

from datetime import date, timedelta

import pandas as pd
from pydantic import BaseModel


class WeekTotals(BaseModel):
    """Revenue and units for a single Monday → Sunday week."""

    week_start: date
    week_end: date
    revenue: float
    units: int


class ProductBreakdown(BaseModel):
    """Per-product revenue and units for the current week."""

    product: str
    revenue: float
    units: int


class RegionBreakdown(BaseModel):
    """Per-region revenue and units for the current week."""

    region: str
    revenue: float
    units: int


class WeeklySummary(BaseModel):
    """Typed weekly sales summary handed off to the report generator.

    Revenues are rounded to two decimals (currency); quantities are ints.
    Percentage changes are fractions — ``0.15`` means a 15% increase — and are
    ``None`` when the prior week has no data or its value is zero (the change is
    undefined and would divide by zero).
    """

    reference_date: date
    current_week: WeekTotals
    prior_week: WeekTotals | None
    by_product: list[ProductBreakdown]
    by_region: list[RegionBreakdown]
    top_products_by_revenue: list[ProductBreakdown]
    top_regions_by_revenue: list[RegionBreakdown]
    revenue_pct_change: float | None
    units_pct_change: float | None


def summarize_weekly(df: pd.DataFrame, reference_date: date | None = None) -> WeeklySummary:
    """Summarize ``df`` into the current and prior Monday → Sunday weeks.

    Breakdowns (by product / by region) and top performers are computed from the
    current week only. Week-over-week compares the headline totals (revenue and
    units) between the two weeks; percentage change is a fraction (``+0.15`` =
    ``+15%``) and is ``None`` when prior-week data is missing or its value is
    zero.

    An empty current week is reported as zero totals with empty breakdowns
    rather than raising, so a scheduled run with no recent sales still produces
    a valid (if uneventful) summary.

    Args:
        df: Sales DataFrame as returned by :func:`load_sales_data`. Must contain
            at least ``date``, ``quantity`` and ``unit_price`` columns.
        reference_date: The date defining the current week. Defaults to today.

    Returns:
        A validated :class:`WeeklySummary`.
    """
    ref = reference_date or date.today()

    current_start = ref - timedelta(days=ref.weekday())  # Monday
    current_end = current_start + timedelta(days=6)  # Sunday
    prior_start = current_start - timedelta(days=7)
    prior_end = current_start - timedelta(days=1)

    sales = df.copy()
    sales["date"] = pd.to_datetime(sales["date"]).dt.normalize()
    sales["_revenue"] = sales["quantity"] * sales["unit_price"]

    current = _week_range(sales, current_start, current_end)
    prior = _week_range(sales, prior_start, prior_end)

    current_totals = _totals(current, current_start, current_end)
    prior_totals = _totals(prior, prior_start, prior_end) if not prior.empty else None

    by_product = _by_product(current)
    by_region = _by_region(current)

    return WeeklySummary(
        reference_date=ref,
        current_week=current_totals,
        prior_week=prior_totals,
        by_product=by_product,
        by_region=by_region,
        top_products_by_revenue=by_product[:5],
        top_regions_by_revenue=by_region[:3],
        revenue_pct_change=_pct_change(
            current_totals.revenue, prior_totals.revenue if prior_totals else None
        ),
        units_pct_change=_pct_change(
            current_totals.units, prior_totals.units if prior_totals else None
        ),
    )


def _week_range(df: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    """Return rows whose date falls within ``[start, end]`` inclusive."""
    mask = (df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))
    return df.loc[mask]


def _totals(df: pd.DataFrame, week_start: date, week_end: date) -> WeekTotals:
    """Revenue and units totals for one week's slice of data."""
    if df.empty:
        revenue = 0.0
        units = 0
    else:
        revenue = round(float(df["_revenue"].sum()), 2)
        units = int(df["quantity"].sum())
    return WeekTotals(week_start=week_start, week_end=week_end, revenue=revenue, units=units)


def _grouped(df: pd.DataFrame, by: str) -> list[dict[str, object]]:
    """Revenue and units by ``by``, sorted by revenue (desc) then ``by`` (asc)."""
    if df.empty:
        return []
    grouped = (
        df.groupby(by, as_index=False)
        .agg(revenue=("_revenue", "sum"), units=("quantity", "sum"))
        .sort_values(["revenue", by], ascending=[False, True])
    )
    return grouped.to_dict(orient="records")


def _by_product(df: pd.DataFrame) -> list[ProductBreakdown]:
    """All products in ``df`` sorted by revenue (desc), then name (asc)."""
    return [
        ProductBreakdown(
            product=str(rec["product"]),
            revenue=round(float(rec["revenue"]), 2),
            units=int(rec["units"]),
        )
        for rec in _grouped(df, "product")
    ]


def _by_region(df: pd.DataFrame) -> list[RegionBreakdown]:
    """All regions in ``df`` sorted by revenue (desc), then name (asc)."""
    return [
        RegionBreakdown(
            region=str(rec["region"]),
            revenue=round(float(rec["revenue"]), 2),
            units=int(rec["units"]),
        )
        for rec in _grouped(df, "region")
    ]


def _pct_change(current: float, prior: float | None) -> float | None:
    """Fractional change ``(current - prior) / prior``; ``None`` if undefined.

    Undefined when ``prior`` is missing (``None``) or zero (would divide by
    zero).
    """
    if prior is None or prior == 0:
        return None
    return round((current - prior) / prior, 4)
