"""Load sales data — from a CSV file or a Google Sheet — into a validated DataFrame.

CSV is the default source (:func:`load_sales_data`); Google Sheets is an optional
alternative (:func:`load_sales_data_from_sheet`). Both feed their rows through a
single shared validator (:func:`_validate_sales_dataframe`) so the row shape
contract is identical regardless of source.

Each row is validated against a pydantic model describing the expected sales
record shape. A row that fails (wrong type, negative quantity, malformed date,
missing required column, ...) is reported with its index; if any row fails,
loading is aborted with a single aggregated error so every problem is surfaced at
once rather than one at a time.

Expected columns (header row, any order):

    date,product,region,quantity,unit_price,salesperson(,extra columns ignored)

* ``date``        — ISO ``YYYY-MM-DD``
* ``product``     — non-empty string
* ``region``      — non-empty string
* ``quantity``    — non-negative integer
* ``unit_price``  — non-negative number
* ``salesperson`` — optional (may be missing entirely or blank)
"""

import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import gspread
import pandas as pd
from google.auth.exceptions import GoogleAuthError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sales_report_generator.config import Settings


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

# The canonical sales column set -- the 5 required plus the optional
# salesperson -- in schema order. Used to build an empty DataFrame for a
# header-only sheet where get_all_records() returns [] (see
# load_sales_data_from_sheet).
_SHEET_COLUMNS = (
    "date",
    "product",
    "region",
    "quantity",
    "unit_price",
    "salesperson",
)

# Retry tuning for the worksheet read (load_sales_data_from_sheet). A dropped
# connection (RemoteDisconnected and its kin are OSError subclasses) or a
# rate-limited / temporarily-unavailable Sheets API (429/500/503) is retried
# these many times with this fixed backoff -- a 403 / 404 is never retried.
_RETRYABLE_API_CODES = {429, 500, 503}
_MAX_READ_ATTEMPTS = 3
_READ_BACKOFF_SECONDS = (0.5, 1.5)  # waits before attempts 2 and 3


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


class GoogleSheetsError(Exception):
    """Raised when loading a Google Sheet as the sales data source fails.

    Wraps the underlying ``gspread`` / ``google-auth`` / transport exception
    (preserved on ``__cause__`` via ``raise ... from``) so callers catch a
    single typed exception and can log context — without the app silently
    succeeding on an empty/garbled read. Mirrors :class:`EmailDeliveryError`.
    """


def _is_retryable_read_error(exc: BaseException) -> bool:
    """Whether a transient worksheet-read failure is worth retrying.

    A dropped connection (``OSError`` — ``RemoteDisconnected``,
    ``ConnectionError``, ...) always is: a fresh HTTPS read often succeeds
    where the previous one's idle connection was closed. A gspread
    :class:`~gspread.exceptions.APIError` is retryable only for a rate-limit
    or server-error code (429/500/503); a 403 permission-denied or a 404
    won't succeed on a retry and is surfaced immediately.
    """
    if isinstance(exc, OSError):
        return True
    if isinstance(exc, gspread.exceptions.APIError):
        return exc.code in _RETRYABLE_API_CODES
    return False


def _read_worksheet_records(
    client: gspread.Client,
    spreadsheet_id: str,
    worksheet_name: str,
) -> list[dict[str, object]]:
    """Open the worksheet and read its records, retrying transient failures.

    ``open_by_key`` + ``get_all_records`` are two HTTPS reads; either can be
    dropped mid-flight (``RemoteDisconnected``) or rate-limited (429/503).
    Retried up to :data:`_MAX_READ_ATTEMPTS` times with a short fixed backoff;
    a non-transient failure (403, 404, ...) or exhaustion surfaces the last
    error so the caller wraps it in :class:`GoogleSheetsError`.
    """
    last_exc: BaseException | None = None
    for attempt in range(_MAX_READ_ATTEMPTS):
        try:
            worksheet = client.open_by_key(spreadsheet_id).worksheet(worksheet_name)
            return worksheet.get_all_records()
        except (gspread.exceptions.GSpreadException, OSError) as exc:
            last_exc = exc
            if attempt + 1 < _MAX_READ_ATTEMPTS and _is_retryable_read_error(exc):
                time.sleep(_READ_BACKOFF_SECONDS[attempt])
                continue
            raise
    raise RuntimeError("unreachable") from last_exc  # pragma: no cover


def load_sales_data_from_sheet(
    spreadsheet_id: str,
    worksheet_name: str,
    credentials_path: str | Path,
) -> pd.DataFrame:
    """Read a worksheet from Google Sheets and return a row-validated DataFrame.

    Authenticates with a service-account key (``gspread.service_account``), opens
    the spreadsheet by id, selects the named worksheet, reads it as records, and
    runs the result through :func:`_validate_sales_dataframe` — the *same* path
    the CSV loader uses — so row validation is identical across sources.

    A worksheet with headers but no data rows reads back as an empty,
    correctly-columned DataFrame — the Sheets analogue of a header-only CSV —
    rather than failing validation.

    The read is retried on a transient failure (a dropped connection such as
    ``RemoteDisconnected``, or a rate-limited / temporarily-unavailable API
    429/500/503) up to :data:`_MAX_READ_ATTEMPTS` times with a short fixed
    backoff; a non-transient failure (403 permission-denied, 404) is surfaced
    immediately without retrying.

    Args:
        spreadsheet_id: The sheet's id (the long string in its URL).
        worksheet_name: Tab to read (defaults to ``Sheet1`` via Settings).
        credentials_path: Path to the service-account JSON key. The sheet must
            be shared as an Editor with the key's ``client_email`` or the API
            returns permission denied.

    Returns:
        The worksheet's rows as a DataFrame once every row passes validation.

    Raises:
        GoogleSheetsError: If the credentials are missing/unreadable/malformed,
            the sheet or worksheet isn't found or isn't shared with the service
            account, or the network transport fails. The original error is on
            ``__cause__``.
        SalesDataValidationError: If required columns are missing or rows fail
            validation (raised by the shared validator, same as the CSV path).
    """
    try:
        try:
            client = gspread.service_account(filename=str(credentials_path))
        except ValueError as exc:
            # A malformed credentials JSON raises json.JSONDecodeError (a
            # ValueError subclass) directly from gspread.service_account()
            # rather than wrapped in GoogleAuthError. Scope this catch to just
            # that call so an unrelated ValueError elsewhere in the block (e.g.
            # from pd.DataFrame) is not mislabeled as a credentials-parsing
            # failure. The message names the credentials file.
            raise GoogleSheetsError(
                f"Failed to parse Google Sheets credentials from {credentials_path!r}"
            ) from exc
        records = _read_worksheet_records(client, spreadsheet_id, worksheet_name)
        # A header-only worksheet (columns present, zero data rows) reads back
        # as [] from gspread; pandas would otherwise infer a columnless
        # DataFrame and the shared validator would reject it with a misleading
        # "missing required columns" -- the sheet has those columns, just no
        # rows yet. Build the empty frame with the expected columns so an empty
        # week validates to an empty DataFrame, matching a header-only CSV.
        df = pd.DataFrame(records) if records else pd.DataFrame(columns=_SHEET_COLUMNS)
    except (gspread.exceptions.GSpreadException, GoogleAuthError, OSError) as exc:
        # GSpreadException: sheet/worksheet not found, API error (incl. the 403
        #   permission-denied the unshared-sheet case returns).
        # GoogleAuthError: bad/expired/unusable service-account credentials.
        # OSError: credentials file missing, or an unwrapped network failure.
        raise GoogleSheetsError(
            f"Failed to read worksheet {worksheet_name!r} from Google Sheet {spreadsheet_id!r}"
        ) from exc

    return _validate_sales_dataframe(df)


def load_sales(settings: Settings) -> pd.DataFrame:
    """Run the appropriate loader based on whether Google Sheets is configured.

    Sheets is used only when BOTH a credentials path and a spreadsheet id are set
    (a sheet id without credentials, or vice versa, would mean a half-finished
    config — fall back to CSV rather than raise mid-config). Otherwise the CSV
    loader is used.

    Centralizes the source-selection decision so callers (the scheduler's
    :func:`run_weekly_report`) take one entry point and don't branch on settings.

    Args:
        settings: Runtime settings; only the data-source fields are read.

    Returns:
        A row-validated DataFrame — via :func:`load_sales_data_from_sheet` when
        Sheets is configured, else :func:`load_sales_data`.

    Raises:
        GoogleSheetsError / SalesDataValidationError: From the chosen loader.
        FileNotFoundError: From the CSV loader if ``sales_data_path`` is absent.
    """
    if (
        settings.google_sheets_credentials_path is not None
        and settings.google_sheets_spreadsheet_id is not None
    ):
        return load_sales_data_from_sheet(
            settings.google_sheets_spreadsheet_id,
            settings.google_sheets_worksheet_name,
            settings.google_sheets_credentials_path,
        )
    return load_sales_data(settings.sales_data_path)
