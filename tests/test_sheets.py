"""Tests for sales_report_generator.data.loaders — Google Sheets data source.

``gspread.service_account`` is replaced by a recording fake so nothing contacts
the real Google Sheets API. The tests assert that the Sheets path validates
through the same shared helper as the CSV path (identical diagnostics), that
``load_sales()`` picks the source from settings, and that gspread/auth failures
surface as :class:`GoogleSheetsError` with the original cause preserved.
"""

import json
from pathlib import Path

import pandas as pd
import pytest
from gspread.exceptions import SpreadsheetNotFound

import sales_report_generator.data.loaders as loaders
from sales_report_generator.config import Settings
from sales_report_generator.data.loaders import (
    GoogleSheetsError,
    SalesDataValidationError,
    load_sales,
    load_sales_data,
    load_sales_data_from_sheet,
)

# Three rows mirroring tests/test_loaders.py's invalid fixture: row 0 bad date
# (month 13), row 1 negative quantity, row 2 valid. The CSV and Sheets forms
# carry identical logical content, so the shared validator sees the same input.
_BAD_CSV = (
    "date,product,region,quantity,unit_price,salesperson\n"
    "2024-13-99,Widget,North,3,9.99,Alice\n"
    "2024-01-02,Gadget,South,-1,19.99,Bob\n"
    "2024-01-03,Heat,West,2,1.5,Cara\n"
)
_BAD_RECORDS = [
    {
        "date": "2024-13-99",
        "product": "Widget",
        "region": "North",
        "quantity": 3,
        "unit_price": 9.99,
        "salesperson": "Alice",
    },
    {
        "date": "2024-01-02",
        "product": "Gadget",
        "region": "South",
        "quantity": -1,
        "unit_price": 19.99,
        "salesperson": "Bob",
    },
    {
        "date": "2024-01-03",
        "product": "Heat",
        "region": "West",
        "quantity": 2,
        "unit_price": 1.5,
        "salesperson": "Cara",
    },
]

# A valid sheet: two rows, one with a blank optional salesperson (get_all_records
# returns "" for empty cells, which validates as a str, unlike CSV's NaN -> None).
_VALID_RECORDS = [
    {
        "date": "2024-01-01",
        "product": "Widget",
        "region": "North",
        "quantity": 3,
        "unit_price": 9.99,
        "salesperson": "Alice",
    },
    {
        "date": "2024-01-02",
        "product": "Gadget",
        "region": "South",
        "quantity": 0,
        "unit_price": 19.99,
        "salesperson": "",
    },
]


class _FakeSheets:
    """Recording stand-in for the gspread client chain.

    One object serves as the client, spreadsheet, and worksheet (duck-typed):
    ``gspread.service_account(filename=...) -> open_by_key(id) -> worksheet(name)
    -> get_all_records()``. Returns ``records`` from ``get_all_records`` or raises
    ``failure`` at the step named by ``raise_on``. Records the call chain so a
    test can assert the ids were wired through correctly.
    """

    def __init__(self, records: list[dict] | None = None) -> None:
        self.records: list[dict] = records or []
        self.raise_on: str | None = None
        self.failure: BaseException | None = None
        self.calls: list[tuple] = []

    def _maybe_raise(self, name: str) -> None:
        if name == self.raise_on and self.failure is not None:
            raise self.failure

    def service_account(self, *, filename: str) -> _FakeSheets:
        self.calls.append(("service_account", filename))
        self._maybe_raise("service_account")
        return self

    def open_by_key(self, spreadsheet_id: str) -> _FakeSheets:
        self.calls.append(("open_by_key", spreadsheet_id))
        self._maybe_raise("open_by_key")
        return self

    def worksheet(self, name: str) -> _FakeSheets:
        self.calls.append(("worksheet", name))
        self._maybe_raise("worksheet")
        return self

    def get_all_records(self) -> list[dict]:
        self.calls.append(("get_all_records",))
        self._maybe_raise("get_all_records")
        return self.records


@pytest.fixture
def fake_sheets(monkeypatch: pytest.MonkeyPatch) -> _FakeSheets:
    """Point ``gspread.service_account`` (as imported by loaders) at the fake."""
    fake = _FakeSheets()
    monkeypatch.setattr(loaders.gspread, "service_account", fake.service_account)
    return fake


def _settings(**overrides: object) -> Settings:
    """Minimal valid Settings; tests override the data-source fields they need.

    ``_env_file=None`` so a stray local ``.env`` can't leak sheets config in.
    """
    return Settings(
        _env_file=None,
        smtp_username="sender@example.com",
        smtp_password="hunter2",
        report_recipient="owner@example.com",
        smtp_host="smtp.example.com",
        smtp_port=587,
        sales_data_path=Path("data/sample_sales.csv"),
        **overrides,
    )


def test_load_from_sheet_reads_records_and_validates(fake_sheets):
    fake_sheets.records = _VALID_RECORDS

    df = load_sales_data_from_sheet("sheet-id-123", "Sales", Path("/tmp/creds.json"))

    assert len(df) == 2
    assert list(df.columns) == [
        "date",
        "product",
        "region",
        "quantity",
        "unit_price",
        "salesperson",
    ]
    # The configured ids were wired through the gspread chain in order, with the
    # service-account credentials file handed to service_account.
    assert [c[0] for c in fake_sheets.calls] == [
        "service_account",
        "open_by_key",
        "worksheet",
        "get_all_records",
    ]
    assert fake_sheets.calls[0] == ("service_account", "/tmp/creds.json")
    assert fake_sheets.calls[1] == ("open_by_key", "sheet-id-123")
    assert fake_sheets.calls[2] == ("worksheet", "Sales")


def test_sheets_path_aggregates_validation_errors_identically_to_csv(fake_sheets, tmp_path):
    # The regression that proves the refactor: both sources feed the SAME shared
    # validator, so identical bad rows must raise identical diagnostics.
    fake_sheets.records = _BAD_RECORDS
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text(_BAD_CSV)

    with pytest.raises(SalesDataValidationError) as sheet_err:
        load_sales_data_from_sheet("id", "Sheet1", Path("/tmp/creds.json"))
    with pytest.raises(SalesDataValidationError) as csv_err:
        load_sales_data(csv_path)

    # Same validator -> same message (row indices, field names, ordering).
    assert sheet_err.value.args[0] == csv_err.value.args[0]
    msg = sheet_err.value.args[0]
    assert "row 0" in msg and "date" in msg
    assert "row 1" in msg and "quantity" in msg
    assert "row 2" not in msg  # the valid row is never reported


def test_load_sales_uses_sheets_when_credit_and_id_are_both_configured(monkeypatch):
    sheet_calls: list[tuple] = []
    csv_calls: list[object] = []
    monkeypatch.setattr(
        loaders,
        "load_sales_data_from_sheet",
        lambda *a, **k: sheet_calls.append((a, k)) or pd.DataFrame(),
    )
    monkeypatch.setattr(loaders, "load_sales_data", lambda p: csv_calls.append(p) or pd.DataFrame())

    settings = _settings(
        google_sheets_credentials_path=Path("/tmp/creds.json"),
        google_sheets_spreadsheet_id="sheet-id",
        google_sheets_worksheet_name="Sales",
    )
    load_sales(settings)

    assert csv_calls == []
    assert len(sheet_calls) == 1
    assert sheet_calls[0][0] == ("sheet-id", "Sales", Path("/tmp/creds.json"))


@pytest.mark.parametrize(
    "overrides",
    [
        {"google_sheets_credentials_path": None, "google_sheets_spreadsheet_id": "id"},
        {
            "google_sheets_credentials_path": Path("/tmp/creds.json"),
            "google_sheets_spreadsheet_id": None,
        },
        {},
    ],
    ids=["no-creds", "no-id", "neither"],
)
def test_load_sales_falls_back_to_csv_when_sheets_not_fully_configured(monkeypatch, overrides):
    csv_calls: list[object] = []
    monkeypatch.setattr(loaders, "load_sales_data", lambda p: csv_calls.append(p) or pd.DataFrame())
    monkeypatch.setattr(
        loaders,
        "load_sales_data_from_sheet",
        lambda *a, **k: pytest.fail("Sheets must not be used when not fully configured"),
    )

    settings = _settings(**overrides)
    load_sales(settings)

    # CSV loader got the configured sales_data_path.
    assert csv_calls == [settings.sales_data_path]


def test_sheets_not_found_raises_google_sheets_error_with_cause(fake_sheets):
    fake_sheets.raise_on = "open_by_key"
    fake_sheets.failure = SpreadsheetNotFound("spreadsheet not found")

    with pytest.raises(GoogleSheetsError) as exc_info:
        load_sales_data_from_sheet("missing-id", "Sheet1", Path("/tmp/creds.json"))

    # The original gspread error is preserved on __cause__; the message names the
    # worksheet/sheet context (not the raw gspread message) for the scheduler log.
    assert exc_info.value.__cause__ is fake_sheets.failure
    assert "missing-id" in str(exc_info.value)


def test_missing_credentials_file_raises_google_sheets_error(fake_sheets):
    # The OSError branch: a missing credentials file surfaces as GoogleSheetsError
    # wrapping the FileNotFoundError, not a bare FileNotFoundError.
    fake_sheets.raise_on = "service_account"
    fake_sheets.failure = FileNotFoundError(2, "No such file or directory", "/tmp/missing.json")

    with pytest.raises(GoogleSheetsError) as exc_info:
        load_sales_data_from_sheet("id", "Sheet1", Path("/tmp/missing.json"))

    assert isinstance(exc_info.value.__cause__, FileNotFoundError)


def test_malformed_credentials_json_raises_google_sheets_error(fake_sheets):
    # The dedicated ValueError branch: a garbled credentials JSON raises
    # json.JSONDecodeError (a ValueError subclass) directly from service_account,
    # not wrapped in GoogleAuthError — so it needs its own catch and message.
    fake_sheets.raise_on = "service_account"
    fake_sheets.failure = json.JSONDecodeError("Expecting value", "{ broken", 2)

    with pytest.raises(GoogleSheetsError) as exc_info:
        load_sales_data_from_sheet("id", "Sheet1", Path("/tmp/bad.json"))

    assert isinstance(exc_info.value.__cause__, ValueError)
    assert "/tmp/bad.json" in str(exc_info.value)


def test_header_only_sheet_validates_as_empty_dataframe(fake_sheets, tmp_path):
    # Regression: a sheet with headers but zero data rows reads back as [] from
    # get_all_records(); pandas would infer a columnless DataFrame from that and
    # the shared validator would reject it with a misleading "missing required
    # columns" -- even though the sheet does have those columns, just no data
    # yet. The fix builds the empty frame with the expected columns, so an empty
    # week on the Sheets source validates to an empty DataFrame -- the graceful
    # "no data this week" path that already works for CSV.
    fake_sheets.records = []

    df = load_sales_data_from_sheet("sheet-id", "Sheet1", Path("/tmp/creds.json"))

    assert df.empty
    assert list(df.columns) == [
        "date",
        "product",
        "region",
        "quantity",
        "unit_price",
        "salesperson",
    ]

    # Parity with the equivalent CSV case: a header-only CSV (same columns, no
    # rows) validates to the same empty, correctly-columned DataFrame rather
    # than raising SalesDataValidationError.
    header_only_csv = tmp_path / "header_only.csv"
    header_only_csv.write_text("date,product,region,quantity,unit_price,salesperson\n")
    csv_df = load_sales_data(header_only_csv)

    assert csv_df.empty
    assert list(csv_df.columns) == list(df.columns)
