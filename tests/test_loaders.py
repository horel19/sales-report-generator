"""Tests for sales_report_generator.data.loaders — CSV loading and validation."""

from pathlib import Path

import pandas as pd
import pytest

from sales_report_generator.data.loaders import SalesDataValidationError, load_sales_data

# A valid CSV with an extra ignored column and a blank optional salesperson.
VALID_CSV = (
    "date,product,region,quantity,unit_price,salesperson,note\n"
    "2024-01-01,Widget,North,3,9.99,Alice,first\n"
    "2024-01-02,Gadget,South,0,19.99,,second\n"
)


def _write_csv(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_load_valid_rows(tmp_path: Path):
    path = _write_csv(tmp_path / "valid.csv", VALID_CSV)

    df = load_sales_data(path)

    assert list(df.columns) == [
        "date",
        "product",
        "region",
        "quantity",
        "unit_price",
        "salesperson",
        "note",
    ]
    assert len(df) == 2
    # extra column is preserved; the blank optional salesperson reads as NaN
    assert pd.isna(df.iloc[1]["salesperson"])
    # documented row shape: quantity int, unit_price float
    assert df["quantity"].iloc[0] == 3
    assert df["unit_price"].iloc[0] == pytest.approx(9.99)


def test_invalid_rows_raise_aggregated_error(tmp_path: Path):
    # row 0: bad date (month 13); row 1: negative quantity; row 2: valid.
    csv = (
        "date,product,region,quantity,unit_price,salesperson\n"
        "2024-13-99,Widget,North,3,9.99,Alice\n"
        "2024-01-02,Gadget,South,-1,19.99,Bob\n"
        "2024-01-03,Heat,West,2,1.5,Cara\n"
    )
    path = _write_csv(tmp_path / "invalid.csv", csv)

    with pytest.raises(SalesDataValidationError) as exc_info:
        load_sales_data(path)

    msg = str(exc_info.value)
    assert "row 0" in msg
    assert "date" in msg
    assert "row 1" in msg
    assert "quantity" in msg
    # the valid row is not mentioned
    assert "row 2" not in msg


def test_missing_required_columns_raise(tmp_path: Path):
    csv = "date,product,quantity\n2024-01-01,Widget,3\n"
    path = _write_csv(tmp_path / "missing.csv", csv)

    with pytest.raises(SalesDataValidationError) as exc_info:
        load_sales_data(path)

    msg = str(exc_info.value)
    assert "region" in msg
    assert "unit_price" in msg


def test_missing_file_raises_file_not_found(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_sales_data(tmp_path / "nope.csv")
