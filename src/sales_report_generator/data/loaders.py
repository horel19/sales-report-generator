"""Load sales data from a CSV file into a validated pandas DataFrame.

Each row of the CSV is validated against a pydantic model describing the
expected sales record shape. A row that fails (wrong type, negative quantity,
malformed date, missing required column, ...) is reported with its index; if any
row fails, loading is aborted with a single aggregated error so every problem is
surfaced at once rather than one at a time.

Expected CSV columns (header row, any order):

    date,product,region,quantity,unit_price,salesperson(,extra columns ignored)

* ``date``        — ISO ``YYYY-MM-DD``
* ``product``     — non-empty string
* ``region``      — non-empty string
* ``quantity``    — non-negative integer
* ``unit_price``  — non-negative number
* ``salesperson`` — optional (may be missing entirely or blank)
"""

from collections import defaultdict
from datetime import date
from pathlib import Path

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class SalesRecord(BaseModel):
    """Shape of a single sale, validated row-by-row against the CSV."""

    model_config = ConfigDict(extra="ignore")

    date: date
    product: str
    region: str
    quantity: int = Field(ge=0)
    unit_price: float = Field(ge=0)
    salesperson: str | None = None


# Required columns must be present even on an empty file so a wrong/empty CSV
# fails loudly instead of slipping through as a columnless DataFrame.
_REQUIRED_COLUMNS = {"date", "product", "region", "quantity", "unit_price"}


class SalesDataValidationError(Exception):
    """Raised when one or more sales data rows fail validation."""


def load_sales_data(sales_data_path: str | Path) -> pd.DataFrame:
    """Read ``sales_data_path`` (CSV) and return a row-validated DataFrame.

    Every row is validated against :class:`SalesRecord`. If any row fails, a
    :class:`SalesDataValidationError` aggregating every failure (with row
    indices) is raised and nothing is returned.

    Args:
        sales_data_path: Path to the sales CSV file.

    Returns:
        The DataFrame read from disk once every row passes validation.

    Raises:
        FileNotFoundError: If the file does not exist (from ``pd.read_csv``).
        SalesDataValidationError: If required columns are missing or one or
            more rows do not match the expected sales record shape.
    """
    df = pd.read_csv(sales_data_path)
    return _validate_sales_dataframe(df)


def _validate_sales_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Validate every row of ``df`` against :class:`SalesRecord`, then return it.

    Shared by both data sources — :func:`load_sales_data` (CSV) and the Google
    Sheets loader — so row validation is identical regardless of where the rows
    came from. Required columns must be present even on an empty DataFrame so a
    wrong-shaped source fails loudly instead of slipping through; then each row
    is validated, and any failure aggregates into a single
    :class:`SalesDataValidationError` (with row indices) so every problem is
    surfaced at once rather than one at a time.

    Args:
        df: Raw DataFrame with a header row (column names, any order).

    Returns:
        ``df`` unchanged once every row passes validation.

    Raises:
        SalesDataValidationError: If required columns are missing or one or
            more rows do not match the expected sales record shape.
    """
    missing_columns = _REQUIRED_COLUMNS - set(df.columns)
    if missing_columns:
        raise SalesDataValidationError(
            "Missing required columns: " + ", ".join(sorted(missing_columns)),
        )

    errors: dict[int, list[str]] = defaultdict(list)
    for index, record in enumerate(_records_with_na_as_none(df)):
        try:
            SalesRecord(**record)
        except ValidationError as exc:
            for err in exc.errors():
                field = ".".join(str(part) for part in err["loc"]) or "<row>"
                errors[index].append(f"{field}: {err['msg']}")

    if errors:
        details = "\n".join(
            f"  row {index}: {'; '.join(msgs)}" for index, msgs in sorted(errors.items())
        )
        raise SalesDataValidationError(f"Sales data validation failed:\n{details}")

    return df


def _records_with_na_as_none(df: pd.DataFrame) -> list[dict[str, object]]:
    """Return CSV rows with pandas NA values converted to ``None``.

    pydantic does not treat ``NaN`` as "absent", so blank optional cells would
    otherwise be rejected. Converting them to ``None`` lets optional fields fall
    back to their default while still flagging blanks in *required* fields.
    """
    return [
        {col: (None if pd.isna(value) else value) for col, value in row.items()}
        for row in df.to_dict(orient="records")
    ]
